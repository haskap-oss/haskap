# harness/voice/denoise.py
# Purpose: "Clean up background noise first": the pinned speech-enhancement model that cleans each clip before the speech model writes it down, its download, its switch and whether it is used now.
# Used by: harness.voice.transcribe (the model a clip is cleaned with, when the switch is on),
#   harness.voice.route (Settings, Voice and look: the switch, Download, Cancel and Try it),
#   tests/voice/test_voice_denoise.py.
#
# config/toolchains.yaml pins it (voice.denoise): GTCRN as k2-fsa exported it, its Hugging Face
# revision, the file's size and sha256, and its licence, which must be one the licence policy
# (voice.licence_policy) allows freely before anything is downloaded. It is downloaded only when
# the person turns the switch on or presses Download, in the background, through voice input's
# installer (harness.voice.install.fetch: size and sha256 checked as it arrives), into
# install_root()/voice-denoise-<digest>/ (model/, runtime.json, the marker), where digest covers
# the pins and LAYOUT. Before the marker is written the installed engine cleans the pinned check
# clip with it and the default speech model must still hear the clip's words. The switch is a
# setting in <config_dir>/voice.json ("denoise": true), off by default. When it is on and the
# model is installed and its file is still the pinned one (checked by sha256 before use, once per
# file size and modification time), the confined driver cleans each clip with it before the
# speech model reads it (harness.voice.driver). It only ever touches what the person said, never
# Haskap's own voice on a call. Nothing is downloaded when someone talks.

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
from pathlib import Path

from harness.runtime import private_json, toolchains
from harness.voice import runtime

PREFIX = "voice-denoise-"
LAYOUT = 1
SETTING = "denoise"


# The download was cancelled by the person.
class Cancelled(Exception):
    pass


# Returns: The pin (voice.denoise of config/toolchains.yaml), or {} when it is missing or its file
#   lacks a path, size or sha256.
def declared() -> dict:
    d = runtime.declared().get("denoise") or {}
    f = ((d.get("files") or {}).get("model") or {}) if isinstance(d, dict) else {}
    if not d.get("source") or not d.get("revision") or not f.get("path") or not f.get("size") \
            or not f.get("sha256"):
        return {}
    return d


# Returns: The bytes the model's file takes (0 when it is not pinned).
def size(decl: dict | None = None) -> int:
    decl = declared() if decl is None else decl
    return int(((decl.get("files") or {}).get("model") or {}).get("size") or 0)


# Returns: The sha256 hex digest of the pin and LAYOUT.
def digest(decl: dict | None = None) -> str:
    decl = declared() if decl is None else decl
    pins = {"layout": LAYOUT, **{k: decl.get(k) for k in ("source", "revision", "files",
                                                           "licence")}}
    return hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()


# Returns: The folder it is installed in.
def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


# Returns: The installed model file, or None when it is not installed.
def model_file(decl: dict | None = None) -> Path | None:
    decl = declared() if decl is None else decl
    if not decl:
        return None
    home = home_dir(decl)
    try:
        if (home / toolchains.MARKER).read_text().strip() != digest(decl):
            return None
    except OSError:
        return None
    f = home / runtime.MODEL / Path(str(decl["files"]["model"]["path"])).name
    return f if f.is_file() else None


# Returns: Whether it is installed.
def installed() -> bool:
    return model_file() is not None


# Returns: "" when the installed file is still the pinned one (size and sha256, checked once per
#   file size and modification time), else why not.
def check_file(path: Path | None = None) -> str:
    decl = declared()
    path = model_file(decl) if path is None else path
    if path is None:
        return "it is not downloaded"
    pin = decl["files"]["model"]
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


# Saves the switch. When it is turned on and the model is not installed, its download starts.
# Returns: The download's state when one started, else {}.
def set_enabled(on: bool) -> dict:
    from harness.voice import choices

    with private_json.locked("voice.lock"):
        doc = choices.saved()
        private_json.write_json(choices.settings_file(), {**doc, "version": 1, SETTING: bool(on)})
    if on and declared() and not installed():
        return start_download()
    return {}


# Returns: The model to clean clips with now: its file when the switch is on, it is installed
#   and its file is the pinned one; else None.
def in_use() -> Path | None:
    if not enabled():
        return None
    f = model_file()
    return f if f is not None and not check_file(f) else None


# Returns: Why the pinned licence may not be installed ("" when the policy allows it freely).
def licence_problem(decl: dict) -> str:
    from harness.runtime import licences

    lic = str(decl.get("licence") or "")
    allowed = set(licences.policy().get("permissive") or ())
    if lic not in allowed:
        return (f"its licence ({lic or 'none named'}) is not one the licence policy "
                f"({licences.POLICY_FILE}) allows")
    return ""


# Installs the pinned model unless it is installed already.
# Inputs: progress(done_bytes) is called as the file arrives; it may raise (Cancelled) to stop.
# Returns: A line for the person.
# Errors: InstallError when nothing is pinned, the licence is not allowed, voice input itself is
#   not installed, the file is not the pinned one or the self-check fails (nothing is installed
#   then); Cancelled; OSError and URLError propagate.
def install(progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install

    decl = declared()
    if not decl:
        raise InstallError("refused: config/toolchains.yaml pins no noise filter (voice.denoise)")
    why = licence_problem(decl)
    if why:
        raise InstallError(f"refused: the noise filter is not installed: {why}")
    if installed():
        return f"The noise filter is installed at {home_dir(decl)}"
    rt = runtime.find()
    if rt is None:
        raise InstallError(f"refused: voice input is not installed; run {runtime.INSTALL_HINT}")
    dest = home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    pin = decl["files"]["model"]
    name = Path(str(pin["path"])).name
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".voice-denoise-") as tmp:
        home = Path(tmp) / "home"
        (home / runtime.MODEL).mkdir(parents=True)
        voice_install.fetch(runtime.file_url(decl, str(pin["path"])), home / runtime.MODEL / name,
                            int(pin["size"]), str(pin["sha256"]).lower(), progress=progress)
        if progress is not None:
            progress(int(pin["size"]))
        info = {"format": 1, "digest": digest(decl), "id": decl.get("id"),
                "model": {k: decl.get(k) for k in ("name", "licence", "source", "revision")}}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n")
        heard = self_check(rt, home / runtime.MODEL / name)
        info["check"] = {"heard": heard}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n")
        (home / toolchains.MARKER).write_text(digest(decl) + "\n")
        shutil.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"The noise filter is installed at {dest}; the check clip was heard as: {heard!r}"


# Cleans the installed check clip with the model at path and turns it into text with the
# default speech model, confined.
# Returns: What it heard. Errors: InstallError when it fails or hears less than
#   install.CHECK_SHARE of the clip's words.
def self_check(rt: runtime.Runtime, path: Path) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install
    from harness.voice import transcribe

    try:
        got = transcribe.transcribe(rt.check.read_bytes(), rt=rt, use_owner=False, denoise=path)
    except (transcribe.VoiceError, OSError) as exc:
        raise InstallError(f"refused: the noise filter could not be checked: {exc}") from None
    want = voice_install.words(str((runtime.declared().get("check") or {}).get("says") or ""))
    heard = set(voice_install.words(got["text"]))
    if sum(w in heard for w in want) / max(1, len(want)) < voice_install.CHECK_SHARE:
        raise InstallError(f"refused: with the noise filter the check clip was heard as "
                           f"{got['text']!r}, not its words")
    return got["text"]


# ---------------------------------------------------------------- the download in the background

_STATE: dict = {}
_CANCEL = threading.Event()
_LOCK = threading.Lock()


# Returns: The download's state: {} when none runs or failed, else {"state": "installing" |
#   "failed", "done", "total", "error", "cancelling"}.
def download_state() -> dict:
    with _LOCK:
        return dict(_STATE)


# Starts downloading the model in the background (nothing when it is installed or under way).
# Returns: Its state.
def start_download() -> dict:
    from harness.voice import choices

    total = size()
    with _LOCK:
        if _STATE.get("state") == "installing":
            return dict(_STATE)
        _STATE.clear()
        _STATE.update(state="installing", done=0, total=total, error="", cancelling=False)
        _CANCEL.clear()

    def seen(n: int) -> None:
        if _CANCEL.is_set():
            raise Cancelled()
        with _LOCK:
            _STATE["done"] = min(n, total)

    def work() -> None:
        try:
            install(progress=seen)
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

    threading.Thread(target=work, name="voice-denoise-install", daemon=True).start()
    with _LOCK:
        return dict(_STATE)


# Stops the download under way (it stops at its next block and leaves nothing behind).
# Returns: Its state. Errors: ValueError when none is under way.
def cancel() -> dict:
    with _LOCK:
        if _STATE.get("state") != "installing":
            raise ValueError("The noise filter is not being downloaded.")
        _CANCEL.set()
        _STATE["cancelling"] = True
        return dict(_STATE)


# Removes the installed model (the switch stays as it is; it does nothing until downloaded).
def remove() -> None:
    root = toolchains.install_root()
    for home in root.glob(f"{PREFIX}*") if root.is_dir() else []:
        if home.is_dir() and home.parent == root:
            shutil.rmtree(home)


# Returns: What Settings shows: the switch, the model's name, licence and size, whether it is
#   downloaded, its download's state, and the plain line under the switch.
def overview() -> dict:
    decl = declared()
    st = download_state()
    have = installed()
    state = ("downloaded" if have else "downloading" if st.get("state") == "installing"
             else "failed" if st.get("state") == "failed" else "not_downloaded")
    total = int(st.get("total") or size(decl) or 0)
    return {"pinned": bool(decl), "on": enabled(), "name": str(decl.get("name") or ""),
            "licence": str(decl.get("licence") or ""), "source": str(decl.get("source") or ""),
            "size": size(decl), "state": state,
            "percent": (min(100, int(100 * int(st.get("done") or 0) / total)) if total
                        and state == "downloading" else 0),
            "cancelling": bool(st.get("cancelling")), "error": str(st.get("error") or "")}
