# harness/voice/choices.py
# Purpose: The speech models one may choose for voice input: the pinned list, which one is in use, installing one when chosen, falling back to the default, and removing one.
# Used by: harness.voice.route (Settings, Models & usage, Voice input: /api/voice/status and the
#   ops "choose", "remove" of /api/voice/transcribe), harness.voice.transcribe (the model in use;
#   the fallback), tests/voice/test_voice_choices.py.
#
# config/toolchains.yaml pins them (section voice): voice.model is the default, Whisper base,
# installed with the engine by ./setup.sh install voice (harness.voice.install); voice.choices
# are the others, each pinned the same way (its Hugging Face revision, each file's size and
# sha256) and installed only when the person chooses it. Each goes into a folder of its own,
# install_root()/voice-model-<id>-<digest>/ (model/, runtime.json, the marker), where digest
# covers the choice's pins and its kind's LAYOUT; it counts only when its marker equals that
# digest. Installing one downloads its files beside the destination, checks each by size and
# sha256 (or copies the same bytes from an earlier folder), transcribes the pinned check clip
# with the installed engine in the confined driver (it must hear the clip's words), and only
# then renames the folder into place. One model is in use at a time: the one named in
# <config_dir>/voice.json ({"model": <id>}), when it is pinned and installed, else the default.
# A chosen model that fails to load is recorded there as failed and the default is used until
# the person chooses again. Nothing updates itself and nothing is downloaded when someone talks.

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import private_json, toolchains
from harness.voice import runtime

DEFAULT_ID = "whisper-base"
PREFIX = "voice-model-"
SETTINGS_FILE = "voice.json"
# Changes when a choice's folder layout changes (a new folder then).
LAYOUT = 1


# A choice could not be made: not pinned, not installed, being installed, or the default.
class ChoiceError(ValueError):
    pass


# One pinned speech model: its id, the words the person reads, its pins and its kind.
@dataclass(frozen=True)
class Choice:
    id: str
    name: str
    kind: str
    licence: str
    source: str
    revision: str
    files: dict
    summary: str = ""
    good_at: str = ""
    languages: str = ""
    memory_mb: int = runtime.MEMORY_MB
    default: bool = False

    # Returns: The bytes the model's files take.
    @property
    def size(self) -> int:
        return sum(int(f.get("size") or 0) for f in self.files.values())


# Returns: The Choice of one pin (model is voice.model or an entry of voice.choices; its name
#   the short label the person reads, else its name), or None
#   when its kind is unknown or a part's path, size or sha256 is missing.
def _choice(cid: str, model: dict, default: bool) -> Choice | None:
    kind = str(model.get("kind") or "whisper")
    files = model.get("files") or {}
    parts = runtime.KIND_PARTS.get(kind)
    if not parts or not model.get("source") or not model.get("revision") or any(
            not isinstance(files.get(p), dict) or not files[p].get("path")
            or not files[p].get("size") or not files[p].get("sha256") for p in parts):
        return None
    return Choice(id=cid, name=str(model.get("label") or model.get("name") or cid), kind=kind,
                  licence=str(model.get("licence") or ""), source=str(model["source"]),
                  revision=str(model["revision"]), files={p: dict(files[p]) for p in parts},
                  summary=str(model.get("summary") or ""), good_at=str(model.get("good_at") or ""),
                  languages=str(model.get("languages") or ""),
                  memory_mb=int(model.get("memory_mb") or runtime.MEMORY_MB), default=default)


# Returns: The pinned models, the default first, then voice.choices in their order (a choice
#   whose pins are incomplete is left out: only pinned models are offered).
def catalogue(decl: dict | None = None) -> list[Choice]:
    decl = runtime.declared() if decl is None else decl
    out = []
    base = _choice(str((decl.get("model") or {}).get("id") or DEFAULT_ID),
                   decl.get("model") or {}, True)
    if base is not None:
        out.append(base)
    for cid, model in (decl.get("choices") or {}).items():
        c = _choice(str(cid), model if isinstance(model, dict) else {}, False)
        if c is not None and all(c.id != o.id for o in out):
            out.append(c)
    return out


# Returns: The pinned model of that id, or None.
def find(cid: str, decl: dict | None = None) -> Choice | None:
    return next((c for c in catalogue(decl) if c.id == cid), None)


# Returns: The sha256 hex digest of a choice's pins (its kind, revision and files) and LAYOUT.
def digest(c: Choice) -> str:
    pins = {"layout": LAYOUT, "kind": c.kind, "source": c.source, "revision": c.revision,
            "files": c.files, "licence": c.licence}
    return hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()


# Returns: The folder a (non-default) choice is installed in.
def home_dir(c: Choice) -> Path:
    return toolchains.install_root() / f"{PREFIX}{c.id}-{digest(c)[:12]}"


# Returns: Whether the choice is installed: the default when the engine is (runtime.find()),
#   another when its folder's marker equals its digest.
def installed(c: Choice) -> bool:
    if c.default:
        return runtime.find() is not None
    try:
        return (home_dir(c) / toolchains.MARKER).read_text().strip() == digest(c)
    except OSError:
        return False


# Returns: The engine's Model of an installed choice (the default's is rt.model).
def model_of(c: Choice, rt: runtime.Runtime, home: Path | None = None) -> runtime.Model:
    if c.default:
        return rt.model
    folder = (home or home_dir(c)) / runtime.MODEL
    parts = {p: folder / Path(str(f["path"])).name for p, f in c.files.items()}
    return runtime.Model(name=c.name, licence=c.licence, source=c.source, kind=c.kind, id=c.id,
                         memory_mb=c.memory_mb, **parts)


# Returns: Where the choice is kept: <config_dir>/voice.json.
def settings_file() -> Path:
    return private_json.config_dir() / SETTINGS_FILE


# Returns: The saved setting {"model": id, "failed": {"model", "error", "at"} or absent}; {} when
#   none or unreadable.
def saved() -> dict:
    try:
        raw = json.loads(settings_file().read_text())
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


# Saves the model chosen (and clears a recorded failure). Errors: ChoiceError when it is not
#   pinned or not installed.
def set_chosen(cid: str) -> None:
    c = find(cid)
    if c is None:
        raise ChoiceError(f"{cid!r} is not one of the speech models Haskap offers.")
    if not installed(c):
        raise ChoiceError(f"{c.name} is not installed.")
    with private_json.locked("voice.lock"):
        # The file's other settings (Haskap's voice on a call, harness.voice.speech) are kept.
        doc = {k: v for k, v in saved().items() if k != "failed"}
        private_json.write_json(settings_file(), {**doc, "version": 1, "model": c.id})


# Records that the chosen model failed to load, so the default is used until the person
#   chooses again.
def mark_failed(cid: str, error: str) -> None:
    with private_json.locked("voice.lock"):
        doc = saved()
        doc.update({"version": 1, "failed": {"model": cid, "error": str(error)[:400],
                                              "at": round(time.time())}})
        private_json.write_json(settings_file(), doc)


# Returns: (the choice in use, a plain message or ""): the one chosen when it is pinned,
#   installed and has not failed to load; else the default, with why when it was not the one
#   chosen.
def in_use(decl: dict | None = None) -> tuple[Choice | None, str]:
    cat = catalogue(decl)
    default = next((c for c in cat if c.default), None)
    doc = saved()
    cid = str(doc.get("model") or (default.id if default else ""))
    chosen = next((c for c in cat if c.id == cid), None)
    if chosen is None or chosen.default:
        return default, ("" if chosen is not None or not doc.get("model") else
                         "The speech model you chose is no longer offered, so Haskap uses "
                         f"{default.name if default else 'the default'}.")
    failed = doc.get("failed") if isinstance(doc.get("failed"), dict) else {}
    if failed.get("model") == chosen.id:
        return default, (f"{chosen.name} could not be loaded, so Haskap uses "
                         f"{default.name if default else 'the default'}. Choose it again to "
                         "try once more.")
    if not installed(chosen):
        return default, (f"{chosen.name} is not installed any more, so Haskap uses "
                         f"{default.name if default else 'the default'}.")
    return chosen, ""


# ---------------------------------------------------------------- installing one

# The installs started from Settings: id -> {"state": "installing"|"failed", "done", "total",
#   "error"}; an install that finished is removed (it is then installed).
_INSTALLS: dict[str, dict] = {}
_LOCK = threading.Lock()


# Returns: A copy of the install state of each choice being installed or that failed.
def installs() -> dict[str, dict]:
    with _LOCK:
        return {k: dict(v) for k, v in _INSTALLS.items()}


# Returns: An earlier voice folder's copy of a file with this name, size and sha256, or None.
def _earlier_copy(name: str, size: int, sha256: str, skip: Path) -> Path | None:
    root = toolchains.install_root()
    for home in sorted(root.glob(f"{runtime.PREFIX}*")) if root.is_dir() else []:
        f = home / runtime.MODEL / name
        if home != skip and f.is_file() and f.stat().st_size == size \
                and runtime.sha256_file(f) == sha256:
            return f
    return None


# Installs a pinned non-default model into its own folder unless it is installed already.
# Inputs: progress(done_bytes) is called as the files arrive.
# Returns: A line for the person.
# Errors: harness.runtime.toolchain_install.InstallError when the engine is not installed, a file
#   is not the pinned one, or the self-check does not hear the check clip's words (nothing is
#   installed then); ChoiceError for an unknown or default id. OSError and URLError propagate.
def install_choice(cid: str, progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install

    c = find(cid)
    if c is None:
        raise ChoiceError(f"{cid!r} is not one of the speech models Haskap offers.")
    if c.default:
        raise ChoiceError(f"{c.name} is installed with voice input itself "
                          f"({runtime.INSTALL_HINT}).")
    rt = runtime.find()
    if rt is None:
        raise InstallError("refused: voice input itself is not installed; run "
                           f"{runtime.INSTALL_HINT} first")
    if installed(c):
        return f"{c.name} is installed at {home_dir(c)}"
    dest = home_dir(c)
    dest.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".voice-model-") as tmp:
        home = Path(tmp) / "home"
        (home / runtime.MODEL).mkdir(parents=True)
        for f in c.files.values():
            name, size, sha = Path(str(f["path"])).name, int(f["size"]), str(f["sha256"]).lower()
            earlier = _earlier_copy(name, size, sha, dest)
            if earlier is not None:
                shutil.copyfile(earlier, home / runtime.MODEL / name)
            else:
                url = runtime.file_url({"source": c.source, "revision": c.revision}, str(f["path"]))
                base = done
                install.fetch(url, home / runtime.MODEL / name, size, sha,
                              progress=(lambda got, b=base: progress(b + got)) if progress else None)
            done += size
            if progress:
                progress(done)
        info = {"format": 1, "digest": digest(c), "id": c.id,
                "model": {"name": c.name, "kind": c.kind, "licence": c.licence,
                          "source": c.source, "revision": c.revision}}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n")
        heard = self_check(c, rt, home)
        info["check"] = {"heard": heard}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n")
        (home / toolchains.MARKER).write_text(digest(c) + "\n")
        shutil.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"{c.name} installed at {dest}; the check clip was heard as: {heard!r}"


# Transcribes the installed check clip with the choice's files in home, confined.
# Returns: What it heard. Errors: InstallError when it fails or hears less than
#   install.CHECK_SHARE of the clip's words.
def self_check(c: Choice, rt: runtime.Runtime, home: Path) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install, transcribe

    model = model_of(c, rt, home)
    trial = runtime.Runtime(home=rt.home, engine=rt.engine, model=model, check=rt.check,
                            versions=rt.versions)
    try:
        got = transcribe.transcribe(rt.check.read_bytes(), rt=trial, use_owner=False)
    except transcribe.VoiceError as exc:
        raise InstallError(f"refused: {c.name} could not be checked: {exc}") from None
    want = install.words(str((runtime.declared().get("check") or {}).get("says") or ""))
    heard = set(install.words(got["text"]))
    if sum(w in heard for w in want) / max(1, len(want)) < install.CHECK_SHARE:
        raise InstallError(f"refused: {c.name} heard {got['text']!r}, not the check clip's words")
    return got["text"]


# Starts installing a choice in the background, then makes it the one in use.
# Returns: Its install state. Errors: ChoiceError for an unknown id, the default, or another
#   model being installed.
def start_install(cid: str) -> dict:
    c = find(cid)
    if c is None:
        raise ChoiceError(f"{cid!r} is not one of the speech models Haskap offers.")
    if c.default:
        raise ChoiceError(f"{c.name} is installed with voice input itself.")
    with _LOCK:
        busy = [k for k, v in _INSTALLS.items() if v.get("state") == "installing"]
        if busy and busy != [cid]:
            raise ChoiceError("Another speech model is being installed; wait for it to finish.")
        if busy:
            return dict(_INSTALLS[cid])
        _INSTALLS[cid] = {"state": "installing", "done": 0, "total": c.size, "error": ""}

    def seen(n: int) -> None:
        with _LOCK:
            _INSTALLS[cid]["done"] = min(n, c.size)

    def work() -> None:
        try:
            install_choice(cid, progress=seen)
            set_chosen(cid)
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _INSTALLS[cid] = {"state": "failed", "done": 0, "total": c.size,
                                  "error": _plain(exc)}
            return
        with _LOCK:
            _INSTALLS.pop(cid, None)

    threading.Thread(target=work, name=f"voice-install-{cid}", daemon=True).start()
    with _LOCK:
        return dict(_INSTALLS[cid])


# Returns: A failure of an install in words for the person.
def _plain(exc: Exception) -> str:
    text = str(exc).removeprefix("refused: ")
    if type(exc).__name__ in ("URLError", "TimeoutError", "ConnectionError") or "urlopen" in text:
        return "It could not be downloaded. Check the internet connection and try again."
    return (text[:1].upper() + text[1:])[:400] or "It could not be installed."


# Chooses a model: makes an installed one the one in use, or starts installing it.
# Returns: {"state": "chosen"} or the install state ({"state": "installing", ...}).
# Errors: ChoiceError.
def choose(cid: str) -> dict:
    c = find(cid)
    if c is None:
        raise ChoiceError(f"{cid!r} is not one of the speech models Haskap offers.")
    if installed(c):
        set_chosen(cid)
        with _LOCK:
            _INSTALLS.pop(cid, None)
        return {"state": "chosen"}
    if c.default:
        raise ChoiceError(f"Voice input is not installed. Run {runtime.INSTALL_HINT}.")
    return start_install(cid)


# Removes a non-default model's files; if it was in use, the default is used from then on.
# Errors: ChoiceError for an unknown id, the default, or one being installed.
def remove(cid: str) -> None:
    c = find(cid)
    if c is None:
        raise ChoiceError(f"{cid!r} is not one of the speech models Haskap offers.")
    if c.default:
        raise ChoiceError(f"{c.name} is Haskap's default and stays installed.")
    with _LOCK:
        if (_INSTALLS.get(cid) or {}).get("state") == "installing":
            raise ChoiceError(f"{c.name} is being installed; wait for it to finish.")
        _INSTALLS.pop(cid, None)
    root = toolchains.install_root()
    for home in root.glob(f"{PREFIX}{c.id}-*") if root.is_dir() else []:
        if home.is_dir() and home.parent == root:
            shutil.rmtree(home)
    with private_json.locked("voice.lock"):
        doc = saved()
        if doc.get("model") == cid:
            doc = {k: v for k, v in doc.items() if k != "failed"}
            private_json.write_json(settings_file(), {**doc, "version": 1, "model": DEFAULT_ID})


# Returns: What Settings shows: each pinned model with its words, size and whether it is
#   installed, being installed or in use; the one in use; a message when it is not the one chosen.
def overview() -> dict:
    cur, notice = in_use()
    states = installs()
    rows = []
    for c in catalogue():
        st = states.get(c.id) or {}
        rows.append({"id": c.id, "name": c.name, "summary": c.summary, "good_at": c.good_at,
                     "languages": c.languages, "size": c.size, "memory_mb": c.memory_mb,
                     "licence": c.licence, "source": c.source, "default": c.default,
                     "installed": installed(c), "in_use": cur is not None and cur.id == c.id,
                     "install": st or None})
    return {"choices": rows, "in_use": cur.id if cur else "", "notice": notice}
