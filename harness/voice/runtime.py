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
# The owner's own model (a fine-tune, exported to sherpa-onnx's Whisper format: an encoder, a
# decoder and tokens.txt) is named in <config_dir>/voice-model.json: each file's local path and
# its sha256. It is used instead of the pinned model only when every file is present and its
# digest matches (checked once per file size and modification time).

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import toolchains

PREFIX = "voice-"
# Changes when the installed folder's layout changes (a new folder then).
LAYOUT = 1
INFO = "runtime.json"
ENGINE = "engine"
MODEL = "model"
CHECK = "check"
OWNER_FILE = "voice-model.json"
INSTALL_HINT = "./setup.sh install voice"
# The parts a Whisper model in sherpa-onnx's format has.
PARTS = ("encoder", "decoder", "tokens")


# A model the engine can load: its three files, its name, licence and where it came from.
@dataclass(frozen=True)
class Model:
    name: str
    encoder: Path
    decoder: Path
    tokens: Path
    licence: str = ""
    source: str = ""
    owner: bool = False

    # Returns: The model's files (encoder, decoder, tokens).
    def files(self) -> tuple[Path, Path, Path]:
        return (self.encoder, self.decoder, self.tokens)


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


# Returns: The voice section of config/toolchains.yaml ({} when none).
def declared() -> dict:
    return toolchains.declared().get("voice") or {}


# Returns: The sha256 hex digest of the pins: the section, LAYOUT and the files it names (the
#   requirement file and the licence policy; an unreadable one counts as empty).
def digest(decl: dict | None = None) -> str:
    from harness.paths import harness_root

    decl = declared() if decl is None else decl
    h = hashlib.sha256(json.dumps({"layout": LAYOUT, "voice": decl}, sort_keys=True).encode())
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
        return (home / toolchains.MARKER).read_text().strip()
    except OSError:
        return ""


# Returns: The installed voice input of the declared pins, or None (files only; nothing runs).
def find() -> Runtime | None:
    decl = declared()
    model = decl.get("model") or {}
    files = model.get("files") or {}
    if not decl or any(part not in files for part in PARTS):
        return None
    home = home_dir(decl)
    if _marker(home) != digest(decl) or not (home / ENGINE).is_dir():
        return None
    try:
        meta = json.loads((home / INFO).read_text())
    except (OSError, ValueError):
        meta = {}
    m = Model(name=str(model.get("name") or "the pinned model"),
              licence=str(model.get("licence") or ""), source=str(model.get("source") or ""),
              **{part: home / MODEL / Path(str(files[part]["path"])).name for part in PARTS})
    check = home / CHECK / Path(str((decl.get("check") or {}).get("path") or "check.wav")).name
    return Runtime(home=home, engine=home / ENGINE, model=m, check=check,
                   versions=dict((meta if isinstance(meta, dict) else {}).get("versions") or {}))


# Says whether voice input can be used here (files only; the installer ran its self-check).
# Returns: {"state": "ready"|"not_installed", "detail", "fix", "home", "model", "engine"}.
def preflight() -> dict:
    decl = declared()
    if not decl:
        return {"state": "not_installed", "detail": "This Haskap pins no speech model.",
                "fix": "", "home": "", "model": "", "engine": ""}
    rt = find()
    if rt is None:
        return {"state": "not_installed",
                "detail": f"Voice input is not installed. Run {INSTALL_HINT} to install the "
                          "speech engine and model (about 200 MB, nothing is sent anywhere "
                          "when you talk).",
                "fix": INSTALL_HINT, "home": str(home_dir(decl)), "model": "", "engine": ""}
    engine = decl.get("engine") or {}
    return {"state": "ready", "detail": "Voice input: ready.", "fix": "", "home": str(rt.home),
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
        spec = json.loads(where.read_text())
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
