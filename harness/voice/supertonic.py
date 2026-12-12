# harness/voice/supertonic.py
# Purpose: German, Korean, Arabic and Indonesian on calls: Supertone's Supertonic 3 voices (voice.speech.supertonic), whose model is under terms of its own (the BigScience OpenRAIL-M licence), fetched only once the person has read those terms and said yes in Settings, Voice; the record of that yes, the install into a folder of its own, its check, and where it stands.
# Used by: harness.voice.speech (its voices, and the files the speech driver loads),
#   harness.voice.call_route (Settings' German, Korean, Arabic and Indonesian voices: the terms, Accept, Turn off),
#   tests/voice/test_voice_supertonic.py.
#
# As every download under terms of its own (harness.entries.optional_terms, harness.entries
# .licence_accept), nothing is fetched until the person accepts the pinned text: the text is
# read from its pinned address and kept only when it is the pinned sha256, and the record keeps
# who accepted it, when, and that sha256 (state_dir/voice-licences/supertonic.json, private to
# the person). Terms that change (a new pin with another sha256) are asked about again, and the
# voices are not used until then. Turning it off removes the record and the installed folder.
# The folder, install_root()/voice-supertonic-<digest>/, holds the archive's model files and
# the terms' text (TERMS); its marker is written only after the confined speech driver has
# said a German sentence with it.

from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock, toolchains
from harness.ui.words import tr

PREFIX = "voice-supertonic-"
LAYOUT = 1
# The pinned files the driver loads, by the name sherpa-onnx's config gives each.
PARTS = ("duration_predictor", "text_encoder", "vector_estimator", "vocoder", "tts_json",
         "unicode_indexer", "voice_style")
# The terms' text, kept beside the model in its folder.
TERMS = "MODEL_LICENSE.txt"
# The sentence the installed voices must say (in German, by the first German voice).
CHECK = ("de", "Hallo, das ist Haskap in einem Anruf.")


class NotAccepted(ValueError):
    pass


# Returns: The voice.speech.supertonic pin when it is complete ({} otherwise: no German or
#   Korean voices are offered).
def pin(decl: dict | None = None) -> dict:
    if decl is None:
        from harness.voice import speech

        decl = speech.declared()
    p = decl.get("supertonic") or {}
    arch, terms, files = p.get("archive") or {}, p.get("terms") or {}, p.get("files") or {}

    def whole(f):
        return isinstance(f, dict) and f.get("url") and f.get("size") and f.get("sha256")
    if not (whole(arch) and whole(terms) and all(files.get(k) for k in PARTS)
            and p.get("voices") and p.get("languages")):
        return {}
    return p


# Returns: The sha256 of what the folder is made from (the archive, the files kept, the terms
#   and LAYOUT; not the voices' names or the languages).
def digest(p: dict | None = None) -> str:
    p = pin() if p is None else p
    made = {k: p.get(k) for k in ("archive", "strip", "files", "terms")}
    return hashlib.sha256(json.dumps({"layout": LAYOUT, "supertonic": made},
                                     sort_keys=True).encode()).hexdigest()


def home_dir(p: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(p)[:12]}"


# ---------------------------------------------------------------- the person's yes

def record_path() -> Path:
    from harness import paths

    return paths.state_dir() / "voice-licences" / "supertonic.json"


# Returns: The record of the person's yes ({"sha256", "title", "accepted_by", "accepted_at"}),
#   whatever text it was for, or None.
def record() -> dict | None:
    try:
        doc = json.loads(record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("sha256") else None


# Returns: Whether the person accepted exactly the pinned terms.
def accepted(p: dict | None = None) -> bool:
    p = pin() if p is None else p
    got = record()
    return bool(p) and got is not None and got.get("sha256") == p["terms"]["sha256"]


# Returns: The pinned terms' text, read from its pinned address (kept once fetched).
# Errors: NotAccepted when nothing is pinned, or it cannot be fetched, or it is not the pinned
#   text.
def terms_text(p: dict | None = None) -> str:
    from harness.voice import install as voice_install

    p = pin() if p is None else p
    if not p:
        raise NotAccepted(tr("This Haskap pins no German, Korean, Arabic or Indonesian voices."))
    t = p["terms"]
    kept = toolchains.install_root() / f".{PREFIX}terms-{str(t['sha256'])[:16]}.txt"
    try:
        data = kept.read_bytes()
        if hashlib.sha256(data).hexdigest() == t["sha256"]:
            return data.decode("utf-8")
    except OSError:
        pass
    kept.parent.mkdir(parents=True, exist_ok=True)
    try:
        voice_install.fetch(str(t["url"]), kept, int(t["size"]), str(t["sha256"]).lower())
    except Exception as exc:  # said to the person; nothing is accepted
        raise NotAccepted(tr("The licence text could not be fetched ({error}). Check this "
                             "computer is online, then try again.",
                             error=str(exc)[:200])) from exc
    return kept.read_text(encoding="utf-8")


# Records that the person accepted the terms whose sha256 is sha256 (the text Settings showed
#   them, which must be the pinned text, readable now). who: who accepted it (this computer's
#   account name when not given).
# Returns: The record written. Errors: NotAccepted (terms_text), or when sha256 is not the
#   pinned text's.
def accept(sha256: str, who: str = "") -> dict:
    p = pin()
    terms_text(p)
    if sha256 != p["terms"]["sha256"]:
        raise NotAccepted(tr("That is not the licence text pinned now: open it again and read "
                             "it."))
    doc = {"title": str(p["terms"].get("name") or ""), "sha256": p["terms"]["sha256"],
           "accepted_by": who or _account_name(),
           "accepted_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}
    path = record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return doc


# Turns German, Korean, Arabic and Indonesian voices off: the record of the yes and every installed folder go
#   (the person is asked again before anything is fetched).
def turn_off() -> None:
    record_path().unlink(missing_ok=True)
    root = toolchains.install_root()
    for home in root.glob(f"{PREFIX}*") if root.is_dir() else []:
        if home.is_dir():
            file_lock.rmtree(home, ignore_errors=True)
    with _LOCK:
        _INSTALL.clear()


def _account_name() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return f"uid {os.getuid()}"


# ---------------------------------------------------------------- installed

# The installed model: its folder and each file the driver loads (PARTS).
@dataclass(frozen=True)
class Installed:
    home: Path
    files: dict

    def paths(self) -> list[Path]:
        return [self.files[k] for k in PARTS]


def _installed_at(home: Path, p: dict) -> Installed:
    return Installed(home=home, files={k: home / str(p["files"][k]) for k in PARTS})


# Returns: The installed voices when they are pinned, accepted and installed; else None.
def find() -> Installed | None:
    p = pin()
    if not p or not accepted(p):
        return None
    home = home_dir(p)
    try:
        if (home / toolchains.MARKER).read_text(encoding="utf-8").strip() != digest(p):
            return None
    except OSError:
        return None
    inst = _installed_at(home, p)
    return inst if all(f.is_file() for f in inst.paths()) else None


# ---------------------------------------------------------------- installing

_INSTALL: dict = {}
_LOCK = threading.Lock()


# Returns: Where German, Korean, Arabic and Indonesian voices stand: {"state": "not_pinned" | "ask" (never
#   accepted) | "changed" (the terms changed since) | "installing" | "ready" | "failed",
#   "detail" (in words), "done", "total" (bytes), "languages", "terms": {"name", "url",
#   "sha256"}, "accepted_by", "accepted_at"}.
def state() -> dict:
    p = pin()
    if not p:
        return {"state": "not_pinned", "detail": tr("This Haskap pins no German, Korean, Arabic or Indonesian "
                                                    "voices."), "done": 0, "total": 0}
    total = int(p["archive"]["size"])
    got = record() or {}
    base = {"total": total, "languages": list(p["languages"]),
            "terms": {k: p["terms"].get(k) for k in ("name", "url", "sha256")},
            "accepted_by": str(got.get("accepted_by") or ""),
            "accepted_at": str(got.get("accepted_at") or "")}
    if not accepted(p):
        return {**base, "state": "changed" if got else "ask", "done": 0,
                "detail": tr("Its licence changed since you accepted it: read it again to keep "
                             "using these voices.") if got else
                tr("It waits until you have read its licence and accepted it.")}
    if find() is not None:
        return {**base, "state": "ready", "done": total, "detail": tr("Ready.")}
    with _LOCK:
        st = dict(_INSTALL)
    if st.get("state") in ("installing", "failed"):
        return {**base, **st, "detail": tr("Downloading…") if st["state"] == "installing"
                else st.get("error") or tr("They could not be installed.")}
    return {**base, "state": "not_installed", "done": 0,
            "detail": tr("Accepted, not downloaded yet.")}


# Installs the accepted voices unless they are installed already (the call's own voices first,
#   when they are not yet: the check says a sentence through them).
# Inputs: progress(done_bytes) as the archive arrives.
# Returns: A line for the person.
# Errors: NotAccepted when the terms are not accepted; harness.runtime.toolchain_install
#   .InstallError when voice input's engine is missing, the archive is not the pinned one, it
#   holds no pinned file, or the check sentence is not said. OSError and URLError propagate.
def install(progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install
    from harness.voice import runtime, speech

    p = pin()
    if not p:
        raise InstallError("refused: voice.speech.supertonic is not pinned completely")
    if not accepted(p):
        raise NotAccepted("refused: its licence is not accepted")
    if find() is not None:
        return f"German, Korean, Arabic and Indonesian voices are installed at {home_dir(p)}"
    rt = runtime.find()
    if rt is None:
        raise InstallError(f"refused: voice input is not installed; {runtime.install_clause()}")
    if speech.find() is None:
        speech.install()
    text = terms_text(p)
    dest = home_dir(p)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=f".{PREFIX}") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        arch = p["archive"]
        src = Path(tmp) / speech._url_name(arch["url"])
        voice_install.fetch(str(arch["url"]), src, int(arch["size"]),
                            str(arch["sha256"]).lower(), progress=progress)
        keep = [str(v) for v in p["files"].values()]
        n = speech._unpack(src, home, keep, str(p.get("strip") or ""))
        src.unlink()
        inst = _installed_at(home, p)
        if n < len(keep) or not all(f.is_file() for f in inst.paths()):
            raise InstallError("refused: the archive does not hold every pinned file")
        (home / TERMS).write_bytes(text.encode("utf-8"))     # the pinned bytes (no CRLF on Windows)
        seconds = check(rt, speech.find(), inst)
        info = {"format": 1, "digest": digest(p), "versions": rt.versions,
                "model": {k: p.get(k) for k in ("name", "licence", "source")},
                "terms": {k: p["terms"].get(k) for k in ("name", "url", "sha256")},
                "check": {"said": CHECK[1], "seconds": seconds}}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest(p) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"German, Korean, Arabic and Indonesian voices are installed at {dest}"


# Says CHECK with the first voice of its language through these files, in the confined speech
# driver. Returns: the seconds said. Errors: InstallError when it is not said in that language.
def check(rt, speech_inst, inst: Installed) -> float:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import speech
    from harness.voice.worker import WorkerError

    lang, words = CHECK
    v = next((x for x in speech.voices(usable=False) if x.engine == "supertonic"
              and x.lang == lang), None)
    if v is None or speech_inst is None:
        raise InstallError("refused: no German voice is pinned, or the call's voices are not "
                           "installed")
    try:
        sp = speech.Speaker(rt, speech_inst, supertonic=inst)
        try:
            clips = list(sp.say(words, v, threading.Event(), lang=lang))
            langs = list(sp.said_langs)
            why = sp.worker.said()[-300:]
        finally:
            sp.close()
    except WorkerError as exc:
        raise InstallError(f"refused: the German voices could not be checked: {exc}") from None
    seconds = sum(len(c[2]) / 2 / max(1, c[1]) for c in clips)
    if seconds < 1.0 or not langs or any(x != lang for x in langs):
        raise InstallError("refused: the German check sentence was not said "
                           + (f"({why.strip()})" if why.strip() else ""))
    return round(seconds, 2)


# Starts installing in the background. Returns: its state.
def start_install() -> dict:
    p = pin()
    total = int(p["archive"]["size"]) if p else 0
    with _LOCK:
        if _INSTALL.get("state") == "installing":
            return state()
        _INSTALL.clear()
        _INSTALL.update(state="installing", done=0, total=total, error="")

    def seen(n: int) -> None:
        with _LOCK:
            _INSTALL["done"] = min(n, total)

    def work() -> None:
        from harness.voice import choices

        try:
            install(progress=seen)
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _INSTALL.update(state="failed", done=0, error=choices._plain(exc))
            return
        with _LOCK:
            _INSTALL.clear()

    threading.Thread(target=work, name="voice-supertonic-install", daemon=True).start()
    return state()
