# harness/voice/denoise.py
# Purpose: "Clean up background noise first": the pinned noise-removal models that may clean each clip before the speech model writes it down (GTCRN and the DPDFNet family), the one picked, each one's download (one at a time, with Cancel) and Delete, the switch, and which one is used now.
# Used by: harness.voice.transcribe (the model a clip is cleaned with, when the switch is on),
#   harness.voice.route (Settings, Voice & look: the switch, the list's Download, Cancel, pick
#   and Delete, and Test your setup), tests/voice/test_voice_denoise.py, tests/voice/settings_world.py.
#
# config/toolchains.yaml pins them: voice.denoise is the default, GTCRN as k2-fsa exported it,
# and voice.denoise.choices the others (DPDFNet, DPDFNet 2, 4 and 8, from Ceva's own Hugging Face
# repository); each by its Hugging Face revision, its file's size and sha256, its licence (which
# must be one the licence policy, voice.licence_policy, allows freely before anything is
# downloaded) and its kind, which says how the engine loads it ("gtcrn" or "dpdfnet"). Each is
# downloaded only when the person presses its Download (or turns the switch on while the one
# picked is not downloaded), in the background, one at a time, through voice input's installer
# (harness.voice.install.fetch: size and sha256 checked as it arrives), into
# install_root()/voice-denoise-<digest>/ (model/, runtime.json, the marker), where digest covers
# the model's pins and LAYOUT (so GTCRN keeps the folder it always had). Before the marker is
# written the installed engine cleans the pinned check clip with it and the default speech model
# must still hear the clip's words. The settings are in <config_dir>/voice.json: "denoise" (the
# switch, off by default) and "denoise_model" (the one picked; a setup that never picked one
# keeps GTCRN). Only a downloaded model can be picked, and the one picked cannot be deleted. When
# the switch is on and the one picked is installed and its file is still the pinned one (checked
# by sha256 before use, once per file size and modification time), the confined driver cleans
# each clip with it before the speech model reads it (harness.voice.driver). It only ever
# touches what the person said, never Haskap's own voice on a call. Nothing is downloaded when
# someone talks.

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock, private_json, toolchains
from harness.ui.words import catalog_text
from harness.voice import runtime

PREFIX = "voice-denoise-"
LAYOUT = 1
SETTING = "denoise"
MODEL_SETTING = "denoise_model"
DEFAULT_ID = "gtcrn"
# The kinds of model the driver knows how to run (harness.voice.driver.denoise).
KINDS = ("gtcrn", "dpdfnet")
# What one model adds to a transcription's memory limit when its pin names none (MB).
MEMORY_MB = 512


# The download was cancelled by the person.
class Cancelled(Exception):
    pass


# One pinned noise-removal model: its id, the words the person reads, its kind and its pins.
@dataclass(frozen=True)
class Filter:
    id: str
    name: str
    kind: str
    licence: str
    source: str
    revision: str
    files: dict
    summary: str = ""
    memory_mb: int = MEMORY_MB
    default: bool = False

    # Returns: The bytes its file takes.
    @property
    def size(self) -> int:
        return int((self.files.get("model") or {}).get("size") or 0)

    # Returns: Its pins as a dict (what digest() covers, and what install() reads).
    @property
    def pin(self) -> dict:
        return {"id": self.id, "name": self.name, "source": self.source,
                "revision": self.revision, "files": self.files, "licence": self.licence}


# The model a clip is cleaned with: its kind (how the engine loads it), its file, what it adds to
#   the transcription's memory limit, and its name.
@dataclass(frozen=True)
class Cleaner:
    kind: str
    model: Path
    memory_mb: int = MEMORY_MB
    name: str = ""


# Returns: The default pin (voice.denoise of config/toolchains.yaml), or {} when it is missing
#   or its file lacks a path, size or sha256.
def declared() -> dict:
    d = runtime.declared().get("denoise") or {}
    return d if isinstance(d, dict) and _filter(DEFAULT_ID, d, True) is not None else {}


# Returns: The Filter of one pin (the default's id is its own "id"), or None when its kind is
#   unknown or its source, revision or file's path, size or sha256 is missing.
def _filter(fid: str, d: dict, default: bool) -> Filter | None:
    f = ((d.get("files") or {}).get("model") or {}) if isinstance(d, dict) else {}
    kind = str((d or {}).get("kind") or "gtcrn")
    if kind not in KINDS or not d.get("source") or not d.get("revision") or not f.get("path") \
            or not f.get("size") or not f.get("sha256"):
        return None
    return Filter(id=str(d.get("id") or fid) if default else fid,
                  name=str(d.get("label") or d.get("name") or fid), kind=kind,
                  licence=str(d.get("licence") or ""), source=str(d["source"]),
                  revision=str(d["revision"]), files={"model": dict(f)},
                  summary=str(d.get("summary") or ""),
                  memory_mb=int(d.get("memory_mb") or MEMORY_MB), default=default)


# Returns: The pinned models: the default first, then voice.denoise.choices in their order (one
#   whose pins are incomplete is left out).
def catalogue() -> list[Filter]:
    d = runtime.declared().get("denoise") or {}
    if not isinstance(d, dict):
        return []
    out = []
    base = _filter(DEFAULT_ID, d, True)
    if base is not None:
        out.append(base)
    for fid, pin in (d.get("choices") or {}).items():
        f = _filter(str(fid), pin if isinstance(pin, dict) else {}, False)
        if f is not None and all(f.id != o.id for o in out):
            out.append(f)
    return out


# Returns: The pinned model of that id, or None.
def find(fid: str) -> Filter | None:
    return next((f for f in catalogue() if f.id == fid), None)


# Returns: The model of x: a Filter as it is, None the one picked (chosen()), a dict a pin.
def _of(x) -> Filter | None:
    if isinstance(x, Filter):
        return x
    if x is None:
        return chosen()
    if isinstance(x, dict):
        return _filter(DEFAULT_ID, x, True) if x else None
    return find(str(x))


# Returns: The bytes a model's file takes (the one picked when None; 0 when not pinned).
def size(x=None) -> int:
    f = _of(x)
    return f.size if f is not None else 0


# Returns: The sha256 hex digest of a model's pins (source, revision, files, licence) and LAYOUT.
def digest(x=None) -> str:
    f = _of(x)
    pin = f.pin if f is not None else {}
    pins = {"layout": LAYOUT, **{k: pin.get(k) for k in ("source", "revision", "files",
                                                         "licence")}}
    return hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()


# Returns: The folder a model is installed in.
def home_dir(x=None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(x)[:12]}"


# Returns: A model's installed file (the one picked when None), or None when it is not installed.
def model_file(x=None) -> Path | None:
    f = _of(x)
    if f is None:
        return None
    home = home_dir(f)
    try:
        if (home / toolchains.MARKER).read_text(encoding="utf-8").strip() != digest(f):
            return None
    except OSError:
        return None
    path = home / runtime.MODEL / Path(str(f.files["model"]["path"])).name
    return path if path.is_file() else None


# Returns: Whether a model (the one picked when None) is installed.
def installed(x=None) -> bool:
    return model_file(x) is not None


# Returns: "" when a model's installed file (path, or its own) is still the pinned one (size and
#   sha256, checked once per file size and modification time), else why not.
def check_file(path: Path | None = None, x=None) -> str:
    f = _of(x)
    if f is None:
        return "it is not pinned"
    path = model_file(f) if path is None else path
    if path is None:
        return "it is not downloaded"
    pin = f.files["model"]
    try:
        if path.stat().st_size != int(pin["size"]):
            return "its file is not the pinned size"
        if runtime._checked_digest(path) != str(pin["sha256"]).lower():
            return "its file is not the pinned one"
    except OSError as exc:
        return f"its file cannot be read ({exc.strerror or exc})"
    return ""


# Returns: Whether the switch is on (voice.json's "denoise"; off when unset).
def enabled() -> bool:
    from harness.voice import choices

    return choices.saved().get(SETTING) is True


# Returns: The model picked (voice.json's "denoise_model" when it is still pinned, else the
#   default, GTCRN); None when nothing is pinned.
def chosen() -> Filter | None:
    from harness.voice import choices

    cat = catalogue()
    want = str(choices.saved().get(MODEL_SETTING) or DEFAULT_ID)
    return next((f for f in cat if f.id == want), None) or next(
        (f for f in cat if f.default), None) or (cat[0] if cat else None)


# Saves the switch. When it is turned on and the model picked is not installed, its download
# starts.
# Returns: The download's state when one started, else {}.
def set_enabled(on: bool) -> dict:
    from harness.voice import choices

    with private_json.locked("voice.lock"):
        doc = choices.saved()
        private_json.write_json(choices.settings_file(), {**doc, "version": 1, SETTING: bool(on)})
    f = chosen()
    if on and f is not None and not installed(f) and \
            download_state().get("state") != "installing":
        return start_download(f.id)
    return {}


# Picks a downloaded model: the one the switch uses from then on.
# Returns: {"state": "chosen"}. Errors: ValueError when it is not pinned, or not downloaded.
def choose(fid: str) -> dict:
    from harness.voice import choices

    f = find(fid)
    if f is None:
        raise ValueError(f"{fid!r} is not one of the noise-removal models Haskap offers.")
    if not installed(f):
        if (download_state().get("id") == f.id
                and download_state().get("state") == "installing"):
            raise ValueError(f"{f.name} is still downloading; pick it once it is downloaded.")
        raise ValueError(f"{f.name} is not downloaded. Download it first, then pick it.")
    with private_json.locked("voice.lock"):
        doc = choices.saved()
        private_json.write_json(choices.settings_file(), {**doc, "version": 1,
                                                          MODEL_SETTING: f.id})
    return {"state": "chosen"}


# Returns: The Cleaner of a model (the one picked when None) when it is installed and its file
#   is the pinned one, else None.
def cleaner(x=None) -> Cleaner | None:
    f = _of(x)
    path = model_file(f) if f is not None else None
    if path is None or check_file(path, f):
        return None
    return Cleaner(kind=f.kind, model=path, memory_mb=f.memory_mb, name=f.name)


# Returns: The model to clean clips with now: the one picked when the switch is on, it is
#   installed and its file is the pinned one; else None.
def in_use() -> Cleaner | None:
    return cleaner() if enabled() else None


# Returns: Why a pin's licence may not be installed ("" when the policy allows it freely).
def licence_problem(decl) -> str:
    from harness.runtime import licences

    lic = str((decl.pin if isinstance(decl, Filter) else decl).get("licence") or "")
    allowed = set(licences.policy().get("permissive") or ())
    if lic not in allowed:
        return (f"its licence ({lic or 'none named'}) is not one the licence policy "
                f"({licences.POLICY_FILE}) allows")
    return ""


# Installs a pinned model (the one picked when fid is None) unless it is installed already.
# Inputs: progress(done_bytes) is called as the file arrives; it may raise (Cancelled) to stop.
# Returns: A line for the person.
# Errors: InstallError when it is not pinned, its licence is not allowed, voice input itself is
#   not installed, the file is not the pinned one or the self-check fails (nothing is installed
#   then); Cancelled; OSError and URLError propagate.
def install(fid: str | None = None, progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install

    f = chosen() if fid is None else find(fid)
    if f is None:
        raise InstallError("refused: config/toolchains.yaml pins no such noise filter "
                           "(voice.denoise)")
    why = licence_problem(f)
    if why:
        raise InstallError(f"refused: {f.name} is not installed: {why}")
    if installed(f):
        return f"{f.name} is installed at {home_dir(f)}"
    rt = runtime.find()
    if rt is None:
        raise InstallError(f"refused: voice input is not installed; {runtime.install_clause()}")
    dest = home_dir(f)
    dest.parent.mkdir(parents=True, exist_ok=True)
    pin = f.files["model"]
    name = Path(str(pin["path"])).name
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".voice-denoise-") as tmp:
        home = Path(tmp) / "home"
        (home / runtime.MODEL).mkdir(parents=True)
        voice_install.fetch(runtime.file_url(f.pin, str(pin["path"])), home / runtime.MODEL / name,
                            int(pin["size"]), str(pin["sha256"]).lower(), progress=progress)
        if progress is not None:
            progress(int(pin["size"]))
        info = {"format": 1, "digest": digest(f), "id": f.id,
                "model": {"name": f.name, "kind": f.kind, "licence": f.licence,
                          "source": f.source, "revision": f.revision}}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        heard = self_check(rt, Cleaner(kind=f.kind, model=home / runtime.MODEL / name,
                                       memory_mb=f.memory_mb, name=f.name))
        info["check"] = {"heard": heard}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest(f) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"{f.name} is installed at {dest}; the check clip was heard as: {heard!r}"


# Cleans the installed check clip with the model of clean and turns it into text with the
# default speech model, confined.
# Returns: What it heard. Errors: InstallError when it fails or hears less than
#   install.CHECK_SHARE of the clip's words.
def self_check(rt: runtime.Runtime, clean: Cleaner) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install
    from harness.voice import transcribe

    try:
        got = transcribe.transcribe(rt.check.read_bytes(), rt=rt, use_owner=False, denoise=clean)
    except (transcribe.VoiceError, OSError) as exc:
        raise InstallError(f"refused: {clean.name or 'the noise filter'} could not be checked: "
                           f"{exc}") from None
    want = voice_install.words(str((runtime.declared().get("check") or {}).get("says") or ""))
    heard = set(voice_install.words(got["text"]))
    if sum(w in heard for w in want) / max(1, len(want)) < voice_install.CHECK_SHARE:
        raise InstallError(f"refused: with {clean.name or 'the noise filter'} the check clip was "
                           f"heard as {got['text']!r}, not its words")
    return got["text"]


# ---------------------------------------------------------------- the download in the background

_STATE: dict = {}
_CANCEL = threading.Event()
_LOCK = threading.Lock()


# Returns: The download's state: {} when none runs or failed, else {"id", "state": "installing"
#   | "failed", "done", "total", "error", "cancelling"}.
def download_state() -> dict:
    with _LOCK:
        return dict(_STATE)


# Starts downloading a model (the one picked when fid is None) in the background; one download at
# a time.
# Returns: Its state. Errors: ValueError when it is not pinned, is downloaded already, or another
#   model is being downloaded.
def start_download(fid: str | None = None) -> dict:
    from harness.voice import choices

    f = chosen() if fid is None else find(fid)
    if f is None:
        raise ValueError(f"{fid!r} is not one of the noise-removal models Haskap offers.")
    if installed(f):
        raise ValueError(f"{f.name} is downloaded already.")
    total = f.size
    with _LOCK:
        if _STATE.get("state") == "installing":
            if _STATE.get("id") == f.id:
                return dict(_STATE)
            other = find(str(_STATE.get("id") or ""))
            raise ValueError(f"{other.name if other else 'Another noise-removal model'} is being "
                             "downloaded; wait for it to finish, or cancel it.")
        _STATE.clear()
        _STATE.update(id=f.id, state="installing", done=0, total=total, error="",
                      cancelling=False)
        _CANCEL.clear()

    def seen(n: int) -> None:
        if _CANCEL.is_set():
            raise Cancelled()
        with _LOCK:
            _STATE["done"] = min(n, total)

    def work() -> None:
        try:
            install(f.id, progress=seen)
        except Cancelled:
            with _LOCK:
                _STATE.clear()
            return
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _STATE.update(state="failed", done=0, error=choices._plain(exc), cancelling=False)
            return
        with _LOCK:
            _STATE.clear()

    threading.Thread(target=work, name=f"voice-denoise-install-{f.id}", daemon=True).start()
    with _LOCK:
        return dict(_STATE)


# Stops the download under way (it stops at its next block and leaves nothing behind).
# Returns: Its state. Errors: ValueError when none is under way (or not of fid, when given).
def cancel(fid: str | None = None) -> dict:
    with _LOCK:
        if _STATE.get("state") != "installing" or (fid and _STATE.get("id") != fid):
            raise ValueError("That noise-removal model is not being downloaded.")
        _CANCEL.set()
        _STATE["cancelling"] = True
        return dict(_STATE)


# Removes a downloaded model's files: its folder, and any earlier folder of the same id.
# Errors: ValueError when it is not pinned, it is the one picked (pick another first), or it is
#   being downloaded.
def remove(fid: str) -> None:
    f = find(fid)
    if f is None:
        raise ValueError(f"{fid!r} is not one of the noise-removal models Haskap offers.")
    cur = chosen()
    if cur is not None and cur.id == f.id:
        raise ValueError(f"{f.name} is the one picked. Pick another first, then delete it.")
    with _LOCK:
        if _STATE.get("id") == f.id:
            if _STATE.get("state") == "installing":
                raise ValueError(f"{f.name} is being downloaded; cancel it instead.")
            _STATE.clear()
    root = toolchains.install_root()
    for home in root.glob(f"{PREFIX}*") if root.is_dir() else []:
        if not home.is_dir() or home.parent != root:
            continue
        try:
            same = json.loads((home / runtime.INFO).read_text(encoding="utf-8")).get("id") == f.id
        except (OSError, ValueError, AttributeError):
            same = False
        if home == home_dir(f) or same:
            file_lock.rmtree(home)


# Returns: One model's line in Settings: its words, size, memory, licence, state ("downloaded",
#   "downloading" with a percent, "failed" with why, "not_downloaded"), and whether it is the one
#   picked.
def _row(f: Filter, picked: Filter | None, st: dict) -> dict:
    mine = st if st.get("id") == f.id else {}
    have = installed(f)
    state = ("downloaded" if have else "downloading" if mine.get("state") == "installing"
             else "failed" if mine.get("state") == "failed" else "not_downloaded")
    total = int(mine.get("total") or f.size or 0)
    return {"id": f.id, "name": f.name, "summary": catalog_text(f.summary), "kind": f.kind,
            "licence": f.licence, "source": f.source, "size": f.size,
            "memory_mb": f.memory_mb, "default": f.default, "state": state,
            "percent": (min(100, int(100 * int(mine.get("done") or 0) / total)) if total
                        and state == "downloading" else 0),
            "cancelling": bool(mine.get("cancelling")),
            "error": str(mine.get("error") or "") if state == "failed" else "",
            "picked": picked is not None and picked.id == f.id,
            "in_use": picked is not None and picked.id == f.id and have}


# Returns: What Settings shows: the switch, each pinned model's line (choices), the one picked
#   ("chosen") and the model downloading ("downloading"), and, of the one picked, its name,
#   licence, size and state (the switch's own line).
def overview() -> dict:
    picked = chosen()
    st = download_state()
    rows = [_row(f, picked, st) for f in catalogue()]
    mine = next((r for r in rows if r["picked"]), {})
    return {"pinned": bool(rows), "on": enabled(), "chosen": picked.id if picked else "",
            "downloading": str(st.get("id") or "") if st.get("state") == "installing" else "",
            "choices": rows, "name": str(mine.get("name") or ""),
            "licence": str(mine.get("licence") or ""), "source": str(mine.get("source") or ""),
            "size": int(mine.get("size") or 0), "state": str(mine.get("state") or
                                                           "not_downloaded"),
            "percent": int(mine.get("percent") or 0),
            "cancelling": bool(mine.get("cancelling")), "error": str(mine.get("error") or "")}
