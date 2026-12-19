# harness/voice/choices.py
# Purpose: The speech models one may choose for voice input: the pinned list with each one's state, downloading one in the background (and cancelling it), picking a downloaded one, deleting one, checking its files before use, and whether the microphone is ready.
# Used by: harness.voice.route (Settings, Voice & look, Voice: /api/voice/status and the
#   ops "download", "cancel", "choose", "remove" of /api/voice/transcribe), harness.voice.transcribe
#   (the model in use; the fallback; the check before use), harness.voice.speech,
#   tests/voice/test_voice_choices.py, tests/voice/test_voice_models.py.
#
# config/toolchains.yaml pins them (section voice). One is this installation's default
# (harness.voice.runtime.default_id: the one installed here already, and on a fresh computer the
# lightest pinned), installed with the engine by setup and ./setup.sh install voice
# (harness.voice.install), or by its Download in Settings, which runs the same installer; the
# others are choices (runtime.declared gives the section so), each pinned the same way (its Hugging Face revision, each file's
# size and sha256) and downloaded only when the person presses Download. Each goes into a folder
# of its own, install_root()/voice-model-<id>-<digest>/ (model/, runtime.json, the marker), where
# digest covers the choice's pins and its kind's LAYOUT; it counts only when its marker equals
# that digest. Downloading one runs in the background: its files arrive beside the destination,
# each checked by size and sha256 as it arrives (or the same bytes copied from an earlier
# folder), the installed engine transcribes the pinned check clip with it in the confined driver
# (it must hear the clip's words), and only then is the folder renamed into place; Cancel stops
# it at its next block and nothing of it is kept. A download never changes the model in use: a
# model must be downloaded before it can be picked. One model is in use at a time: the one named
# in <config_dir>/voice.json ({"model": <id>}), when it is pinned and installed, else the
# default. Before a model is first used its files are checked against their pins again (each
# file hashed once per its size and modification time): the microphone says "Getting voice
# ready…" until that is done. A chosen model whose files are not the pinned ones, or that fails
# to load, is recorded as failed and the default is used until the person picks it again.
# Nothing updates itself and nothing is downloaded when someone talks.

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock, private_json, toolchains
from harness.ui.words import catalog_text, tr
from harness.voice import runtime

# The id of the model the pins name (voice.model): the default where one is installed already;
# a fresh computer's default is the lightest pinned (harness.voice.runtime.default_id).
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
        return (home_dir(c) / toolchains.MARKER).read_text(encoding="utf-8").strip() == digest(c)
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
        raw = json.loads(settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


# Saves the model chosen (and clears a recorded failure). Errors: ChoiceError when it is not
#   pinned or not installed.
def set_chosen(cid: str) -> None:
    c = find(cid)
    if c is None:
        raise ChoiceError(tr("{name} is not one of the speech models Haskap offers.",
                             name=repr(cid)))
    if not installed(c):
        raise ChoiceError(tr("{name} is not installed.", name=c.name))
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
                         tr("The speech model you chose is no longer offered, so Haskap uses "
                            "{default}.", default=default.name if default else tr("the default")))
    failed = doc.get("failed") if isinstance(doc.get("failed"), dict) else {}
    instead = default.name if default else tr("the default")
    if failed.get("model") == chosen.id:
        return default, tr("{name} could not be loaded, so Haskap uses {default}. Choose it again "
                           "to try once more.", name=chosen.name, default=instead)
    if not installed(chosen):
        return default, tr("{name} is not installed any more, so Haskap uses {default}.",
                           name=chosen.name, default=instead)
    return chosen, ""



# ---------------------------------------------------------------- downloading one

# The downloads started from Settings: id -> {"state": "installing"|"failed", "done", "total",
#   "error", "cancelling"}; one that finished or was cancelled is removed (it is then installed,
#   or as it was before).
_INSTALLS: dict[str, dict] = {}
_CANCELS: dict[str, threading.Event] = {}
_LOCK = threading.Lock()


# The person cancelled a download.
class Cancelled(Exception):
    pass


# Returns: A copy of the download state of each model being downloaded or whose download failed.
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
# Inputs: progress(done_bytes) is called as the files arrive (it may raise, Cancelled, to stop:
#   nothing is left behind then).
# Returns: A line for the person.
# Errors: harness.runtime.toolchain_install.InstallError when the engine is not installed, a file
#   is not the pinned one, or the self-check does not hear the check clip's words (nothing is
#   installed then); ChoiceError for an unknown or default id. OSError and URLError propagate.
def install_choice(cid: str, progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install

    c = find(cid)
    if c is None:
        raise ChoiceError(tr("{name} is not one of the speech models Haskap offers.",
                             name=repr(cid)))
    if c.default:
        raise ChoiceError(tr("{name} is installed with voice input itself ({how}).",
                             name=c.name, how=runtime.install_clause()))
    rt = runtime.find()
    if rt is None:
        raise InstallError("refused: voice input itself is not installed; "
                           f"{runtime.install_clause()} first")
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
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        heard = self_check(c, rt, home)
        info["check"] = {"heard": heard}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest(c) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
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


# Installs voice input itself (the engine and the default model) through its installer.
# Inputs: progress as install_choice's. Returns: A line for the person.
def install_engine(progress=None) -> str:
    from harness.voice import install

    return install.install_voice(progress=progress)


# Returns: The bytes voice input itself downloads (its model files and check clip); 0 when not
#   pinned completely.
def engine_size() -> int:
    from harness.voice import install

    try:
        return sum(f[3] for f in install.wanted(runtime.declared()))
    except Exception:  # noqa: BLE001 - a section that is not complete has no size to say
        return 0


# Starts downloading a model in the background through Haskap's installer: the default
# installs voice input itself with it; another installs voice input first when it is not
# installed yet, then the model into its own folder. A download never changes the model in use:
# the person picks it once it is downloaded (voice input's first install makes the default the
# one in use, as there was none).
# Returns: Its download state. Errors: ChoiceError for an unknown id, one already downloaded, or
#   another model being downloaded.
def start_download(cid: str) -> dict:
    c = find(cid)
    if c is None:
        raise ChoiceError(tr("{name} is not one of the speech models Haskap offers.",
                             name=repr(cid)))
    if installed(c):
        raise ChoiceError(tr("{name} is downloaded already.", name=c.name))
    engine = runtime.find() is None
    total = (engine_size() if engine else 0) + (0 if c.default else c.size)
    with _LOCK:
        busy = [k for k, v in _INSTALLS.items() if v.get("state") == "installing"]
        if busy and busy != [cid]:
            other = find(busy[0])
            raise ChoiceError(
                tr("{name} is being downloaded; wait for it to finish, or cancel it.",
                   name=other.name) if other
                else tr("Another speech model is being downloaded; wait for it to finish, or "
                        "cancel it."))
        if busy:
            return dict(_INSTALLS[cid])
        _INSTALLS[cid] = {"state": "installing", "done": 0, "total": total, "error": "",
                          "cancelling": False}
        stop = _CANCELS[cid] = threading.Event()

    def seen(n: int, base: int = 0) -> None:
        if stop.is_set():
            raise Cancelled()
        with _LOCK:
            if cid in _INSTALLS:
                _INSTALLS[cid]["done"] = min(base + n, total)

    def work() -> None:
        try:
            first = 0
            if engine:
                install_engine(progress=seen)
                first = engine_size()
            if not c.default:
                install_choice(cid, progress=lambda n: seen(n, first))
        except Cancelled:
            with _LOCK:
                _INSTALLS.pop(cid, None)
                _CANCELS.pop(cid, None)
            return
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _INSTALLS[cid] = {"state": "failed", "done": 0, "total": total,
                                  "error": _plain(exc), "cancelling": False}
                _CANCELS.pop(cid, None)
            return
        with _LOCK:
            _INSTALLS.pop(cid, None)
            _CANCELS.pop(cid, None)

    threading.Thread(target=work, name=f"voice-install-{cid}", daemon=True).start()
    with _LOCK:
        return dict(_INSTALLS.get(cid) or {"state": "installing", "done": 0, "total": total})


# Cancels the download of a model under way: it stops at its next block, and nothing of it is
# kept. Returns: Its state. Errors: ChoiceError when it is not being downloaded.
def cancel(cid: str) -> dict:
    c = find(cid)
    with _LOCK:
        st = _INSTALLS.get(cid)
        if not st or st.get("state") != "installing" or cid not in _CANCELS:
            name = c.name if c else repr(cid)
            raise ChoiceError(tr("{name} is not being downloaded.", name=name))
        _CANCELS[cid].set()
        st["cancelling"] = True
        return dict(st)


# Returns: A failure of an install in words for the person.
def _plain(exc: Exception) -> str:
    text = str(exc).removeprefix("refused: ")
    if type(exc).__name__ in ("URLError", "TimeoutError", "ConnectionError") or "urlopen" in text:
        return tr("It could not be downloaded. Check the internet connection and try again.")
    return (text[:1].upper() + text[1:])[:400] or tr("It could not be installed.")


# Picks a downloaded model: it is the one in use from then on.
# Returns: {"state": "chosen"}. Errors: ChoiceError when it is not pinned, still downloading or
#   not downloaded (a model must be downloaded before it can be picked).
def choose(cid: str) -> dict:
    c = find(cid)
    if c is None:
        raise ChoiceError(tr("{name} is not one of the speech models Haskap offers.",
                             name=repr(cid)))
    if not installed(c):
        st = installs().get(cid) or {}
        if st.get("state") == "installing":
            raise ChoiceError(tr("{name} is still downloading; pick it once it is downloaded.",
                                 name=c.name))
        raise ChoiceError(tr("{name} is not downloaded. Download it first, then pick it.",
                             name=c.name))
    set_chosen(cid)
    with _LOCK:
        if (_INSTALLS.get(cid) or {}).get("state") == "failed":
            _INSTALLS.pop(cid, None)
    return {"state": "chosen"}


# Deletes a downloaded model's files. The default stays (it is part of voice input itself), and
#   the model in use is not deleted (pick another first).
# Errors: ChoiceError for an unknown id, the default, the one in use, or one being downloaded.
def remove(cid: str) -> None:
    c = find(cid)
    if c is None:
        raise ChoiceError(tr("{name} is not one of the speech models Haskap offers.",
                             name=repr(cid)))
    if c.default:
        raise ChoiceError(tr("{name} is Haskap's default and stays installed.", name=c.name))
    with _LOCK:
        if (_INSTALLS.get(cid) or {}).get("state") == "installing":
            raise ChoiceError(tr("{name} is being downloaded; cancel it instead.", name=c.name))
    cur, _ = in_use()
    if cur is not None and cur.id == cid:
        raise ChoiceError(tr("{name} is in use. Pick another model first, then delete it.",
                             name=c.name))
    with _LOCK:
        _INSTALLS.pop(cid, None)
        running = list(_CHECKING.get(cid) or [])
    for t in running:
        t.join(timeout=120)
    root = toolchains.install_root()
    for home in root.glob(f"{PREFIX}{c.id}-*") if root.is_dir() else []:
        if home.is_dir() and home.parent == root:
            file_lock.rmtree(home)
    with private_json.locked("voice.lock"):
        doc = saved()
        if doc.get("model") == cid:
            doc = {k: v for k, v in doc.items() if k != "failed"}
            default = next((x.id for x in catalogue() if x.default), DEFAULT_ID)
            private_json.write_json(settings_file(), {**doc, "version": 1, "model": default})


# ---------------------------------------------------------------- ready to listen

# Each model's file check before it is used: (id, each file's path, size and mtime) ->
#   {"state": "checking" | "ok" | "bad", "error"}.
_CHECKS: dict[tuple, dict] = {}
# The file checks running now, by model id (remove waits for them: Windows deletes no file that
#   is open).
_CHECKING: dict[str, list[threading.Thread]] = {}
# Where Settings shows the speech models (the page's address).
SETTINGS_ADDRESS = "#settings/look/voice"


# Returns: What the microphone says when no speech model is downloaded.
def _none_words() -> str:
    return tr("No speech model is downloaded yet. Download one in Settings, Voice & look, and "
              "it runs on this computer.")


# Returns: "" when each of a model's files (the engine's Model, as model_of gives it) is still
#   the pinned one, by size and sha256 (each file hashed once per its size and modification
#   time); else why not.
def check_files(c: Choice, model: runtime.Model) -> str:
    for part, pin in c.files.items():
        path = getattr(model, part, None)
        try:
            if path is None or not Path(path).is_file():
                return tr("its {part} file is missing", part=part)
            if Path(path).stat().st_size != int(pin["size"]):
                return tr("its {part} file is not the pinned size", part=part)
            if runtime._checked_digest(Path(path)) != str(pin["sha256"]).lower():
                return tr("its {part} file is not the pinned one", part=part)
        except OSError as exc:
            return tr("its {part} file cannot be read ({error})", part=part,
                      error=exc.strerror or exc)
    return ""


# Returns: The key of a model's file check: its id and each file's path, size and mtime (None
#   when a file cannot be read).
def _check_key(c: Choice, model: runtime.Model) -> tuple | None:
    out: list = [c.id]
    for part in c.files:
        path = Path(getattr(model, part))
        try:
            st = path.stat()
        except (OSError, TypeError):
            return None
        out.append((str(path), st.st_size, st.st_mtime_ns))
    return tuple(out)


# Starts checking a model's files in the background (the check's result is kept under key).
def _start_check(key: tuple, c: Choice, model: runtime.Model) -> None:
    def work() -> None:
        try:
            why = check_files(c, model)
        except Exception as exc:  # noqa: BLE001 - a check that breaks is a failed check
            why = tr("it could not be checked ({error})", error=exc)
        with _LOCK:
            _CHECKS[key] = {"state": "bad" if why else "ok", "error": why}
            running = _CHECKING.get(c.id) or []
            if threading.current_thread() in running:
                running.remove(threading.current_thread())

    t = threading.Thread(target=work, name=f"voice-check-{c.id}", daemon=True)
    with _LOCK:
        _CHECKING.setdefault(c.id, []).append(t)
        t.start()


# Returns: Whether the microphone can listen now, for the mic and call buttons and Settings:
#   {"state": "ready" | "preparing" | "none", "model" (the name in use, or downloading), "detail"
#   (the words they say), "settings" (where to download one, when "none")}. "preparing" ("Getting
#   voice ready…") while the chosen model is being downloaded or its files are being checked
#   against their pins before it is first used; "none" when no model is downloaded (or the one
#   left is not the pinned one). A chosen model whose files are not the pinned ones is recorded
#   as failed, and the default is used.
def readiness() -> dict:
    rt = runtime.find()
    going = next(((k, v) for k, v in installs().items() if v.get("state") == "installing"), None)
    if rt is None:
        if going is not None:
            c = find(going[0])
            pct = int(100 * int(going[1].get("done") or 0) / max(1, int(going[1].get("total") or 1)))
            name = c.name if c else tr("the speech model")
            return {"state": "preparing", "model": name, "settings": SETTINGS_ADDRESS,
                    "detail": tr("Getting voice ready… ({name} is downloading, {percent}%)",
                                 name=name, percent=min(pct, 100))}
        why = runtime.cannot_run()
        return {"state": "none", "model": "", "settings": SETTINGS_ADDRESS,
                "detail": tr("Voice input cannot run here: {why}.", why=why) if why
                else _none_words()}
    try:
        own = runtime.owner_model()
    except runtime.OwnerModelError as exc:
        return {"state": "none", "model": "", "settings": SETTINGS_ADDRESS,
                "detail": tr("Your own speech model is not used: {error}.", error=exc)}
    if own is not None:
        return {"state": "ready", "model": own.name, "detail": tr("Voice: ready."),
                "settings": ""}
    for _ in range(3):
        cur, _notice = in_use()
        if cur is None:
            break
        model = model_of(cur, rt)
        key = _check_key(cur, model)
        with _LOCK:
            st = dict(_CHECKS.get(key) or {}) if key is not None else {
                "state": "bad", "error": tr("a file of it is missing")}
            if key is not None and not st:
                _CHECKS[key] = {"state": "checking", "error": ""}
        if key is not None and not st:
            _start_check(key, cur, model)
            st = {"state": "checking"}
        if st["state"] == "checking":
            return {"state": "preparing", "model": cur.name, "settings": "",
                    "detail": tr("Getting voice ready… (checking {name})", name=cur.name)}
        if st["state"] == "ok":
            return {"state": "ready", "model": cur.name, "detail": tr("Voice: ready."),
                    "settings": ""}
        if cur.default:
            return {"state": "none", "model": cur.name, "settings": SETTINGS_ADDRESS,
                    "detail": tr("{name} cannot be used: {error}. {fix}", name=cur.name,
                                 error=st.get("error"), fix=runtime.how_to_install("again"))}
        mark_failed(cur.id, f"{cur.name} is not the pinned model: {st.get('error')}")
    return {"state": "none", "model": "", "detail": _none_words(), "settings": SETTINGS_ADDRESS}


# ---------------------------------------------------------------- what Settings shows

# The Whisper sizes in the order Settings lists them; other models follow in their pins' order.
SIZES = ("tiny", "base", "small", "medium", "large", "turbo")


# Returns: Where a model goes in Settings' list: the Whisper sizes in SIZES' order, then the rest.
def _rank(c: Choice, at: int) -> tuple:
    size = c.id.removeprefix("whisper-")
    return (0, SIZES.index(size), at) if c.kind == "whisper" and size in SIZES else (1, 0, at)


# Returns: What Settings shows: each pinned model (Whisper's sizes first, smallest first) with
#   its words, its size (read from its pinned files), its state ("downloaded", "downloading" with
#   a percent, "failed" with why, "not_downloaded") and whether it is the one in use; the one in
#   use; a message when it is not the one chosen; whether the microphone is ready.
def overview() -> dict:
    cur, notice = in_use()
    states = installs()
    rows = []
    cat = catalogue()
    for c in sorted(cat, key=lambda x: _rank(x, cat.index(x))):
        st = states.get(c.id) or {}
        have = installed(c)
        state = ("downloaded" if have else "downloading" if st.get("state") == "installing"
                 else "failed" if st.get("state") == "failed" else "not_downloaded")
        total = int(st.get("total") or 0)
        rows.append({"id": c.id, "name": c.name, "summary": catalog_text(c.summary),
                     "good_at": c.good_at,
                     "languages": c.languages, "size": c.size, "memory_mb": c.memory_mb,
                     "licence": c.licence, "source": c.source, "default": c.default,
                     "kind": c.kind, "installed": have, "state": state,
                     "percent": (min(100, int(100 * int(st.get("done") or 0) / total))
                                 if total and state == "downloading" else 0),
                     "cancelling": bool(st.get("cancelling")),
                     "error": str(st.get("error") or "") if state == "failed" else "",
                     "in_use": cur is not None and cur.id == c.id and have,
                     "install": st or None})
    return {"choices": rows, "in_use": cur.id if cur else "", "notice": notice,
            "ready": readiness()}
