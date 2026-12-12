# harness/voice/hebrew.py
# Purpose: Hebrew on calls: kokoro-hebrew-nc's voice (voice.speech.hebrew) read from renikud's
#   Hebrew G2P, whose training data's terms (SASPEECH) allow non-commercial use only, fetched only
#   once the person has said in Settings, Voice that their use is non-commercial; the record of
#   that word, the install into a folder of its own, its check, and where it stands.
# Used by: harness.voice.speech (its voice, and the files the speech driver loads),
#   harness.voice.call_route (Settings' Hebrew voice: on with the person's word, Turn off),
#   tests/voice/test_voice_hebrew.py.
#
# As every non-commercial part Haskap offers (the catalog's "non-commercial: yes",
# docs/guides/entries.md), nothing is fetched until the person says their use is non-commercial:
# the record keeps the statement they agreed to (its sha256), who and when
# (state_dir/voice-licences/hebrew.json, private to the person). A changed statement is asked
# again, and the voice is not used until then. Turning it off removes the record and the folder.
# The folder, install_root()/voice-hebrew-<digest>/, holds the pinned files and renikud's code
# (its wheel's renikud_onnx/, read by the driver); its marker is written only after the
# confined speech driver has said a Hebrew sentence with it.

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock, toolchains
from harness.ui.words import tr

PREFIX = "voice-hebrew-"
LAYOUT = 1
# The pinned files the driver loads, by role.
PARTS = ("model", "voices", "config", "g2p")
# Where renikud's code is in the folder (the driver puts it on its path).
CODE = "g2p-code"
# The sentence the installed voice must say.
CHECK = ("he", "שלום, זו שיחה עם הסוכן שלך.")
# What the person says to turn the Hebrew voice on: the model's terms, in Haskap's words.
STATEMENT = ("I use the Hebrew voice for non-commercial work only: not for commercial, broadcast "
             "or political needs, and not in a way that harms Shaul Amsterdamski or the Israeli "
             "Public Broadcasting Corporation or suggests they endorse it.")


class NotAccepted(ValueError):
    pass


def statement_sha256() -> str:
    return hashlib.sha256(STATEMENT.encode("utf-8")).hexdigest()


# Returns: The voice.speech.hebrew pin when it is complete ({} otherwise: no Hebrew voice).
def pin(decl: dict | None = None) -> dict:
    if decl is None:
        from harness.voice import speech

        decl = speech.declared()
    p = decl.get("hebrew") or {}
    files = p.get("files") or {}

    def whole(f):
        return (isinstance(f, dict) and f.get("url") and f.get("size") and f.get("sha256")
                and f.get("to"))
    if not (all(whole(files.get(k)) for k in (*PARTS, "g2p_code")) and p.get("voices")
            and p.get("languages")):
        return {}
    return p


# Returns: The sha256 of what the folder is made from (its files and LAYOUT).
def digest(p: dict | None = None) -> str:
    p = pin() if p is None else p
    return hashlib.sha256(json.dumps({"layout": LAYOUT, "hebrew": p.get("files")},
                                     sort_keys=True).encode()).hexdigest()


def home_dir(p: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(p)[:12]}"


# ---------------------------------------------------------------- the person's word

def record_path() -> Path:
    from harness import paths

    return paths.state_dir() / "voice-licences" / "hebrew.json"


# Returns: The record of the person's word ({"sha256", "statement", "accepted_by",
#   "accepted_at"}), whatever statement it was for, or None.
def record() -> dict | None:
    try:
        doc = json.loads(record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("sha256") else None


# Returns: Whether the person agreed to exactly the statement asked now.
def accepted(p: dict | None = None) -> bool:
    p = pin() if p is None else p
    got = record()
    return bool(p) and got is not None and got.get("sha256") == statement_sha256()


# Records that the person said their use is non-commercial: sha256 is the statement Settings
#   showed them (STATEMENT's). who: who said it (this computer's account name when not given).
# Returns: The record written. Errors: NotAccepted when nothing is pinned or sha256 is not the
#   statement asked now.
def accept(sha256: str, who: str = "") -> dict:
    from harness.voice import supertonic

    if not pin():
        raise NotAccepted(tr("This Haskap pins no Hebrew voice."))
    if sha256 != statement_sha256():
        raise NotAccepted(tr("That is not the statement asked now: open it again and read it."))
    doc = {"statement": STATEMENT, "sha256": statement_sha256(),
           "accepted_by": who or supertonic._account_name(),
           "accepted_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}
    path = record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return doc


# Turns the Hebrew voice off: the record of the person's word and every installed folder go
#   (they are asked again before anything is fetched).
def turn_off() -> None:
    record_path().unlink(missing_ok=True)
    root = toolchains.install_root()
    for home in root.glob(f"{PREFIX}*") if root.is_dir() else []:
        if home.is_dir():
            file_lock.rmtree(home, ignore_errors=True)
    with _LOCK:
        _INSTALL.clear()


# ---------------------------------------------------------------- installed

# The installed voice: its folder, each file the driver loads (PARTS) and renikud's code folder.
@dataclass(frozen=True)
class Installed:
    home: Path
    files: dict
    code: Path

    def paths(self) -> list[Path]:
        return [*(self.files[k] for k in PARTS), self.code]


def _installed_at(home: Path, p: dict) -> Installed:
    return Installed(home=home, files={k: home / str(p["files"][k]["to"]) for k in PARTS},
                     code=home / CODE)


# Returns: The installed voice when it is pinned, agreed to and installed; else None.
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
    ok = all(f.is_file() for f in inst.paths()[:len(PARTS)]) \
        and (inst.code / "renikud_onnx" / "__init__.py").is_file()
    return inst if ok else None


# ---------------------------------------------------------------- installing

_INSTALL: dict = {}
_LOCK = threading.Lock()


def _total(p: dict) -> int:
    return sum(int(f["size"]) for f in p["files"].values())


# Returns: Where the Hebrew voice stands: {"state": "not_pinned" | "ask" (never said) |
#   "changed" (the statement changed since) | "installing" | "ready" | "failed" |
#   "not_installed", "detail" (in words), "done", "total" (bytes), "languages", "statement",
#   "sha256", "terms": {"name", "url"}, "accepted_by", "accepted_at"}.
def state() -> dict:
    p = pin()
    if not p:
        return {"state": "not_pinned", "detail": tr("This Haskap pins no Hebrew voice."),
                "done": 0, "total": 0}
    total = _total(p)
    got = record() or {}
    base = {"total": total, "languages": list(p["languages"]),
            # (STATEMENT as the person reads it: the same text, written out for the server's
            # words; test_voice_hebrew checks they are the same.)
            "statement": tr("I use the Hebrew voice for non-commercial work only: not for "
                            "commercial, broadcast or political needs, and not in a way "
                            "that harms Shaul Amsterdamski or the Israeli Public "
                            "Broadcasting Corporation or suggests they endorse it."),
            "sha256": statement_sha256(),
            "terms": {k: (p.get("terms") or {}).get(k) for k in ("name", "url")},
            "accepted_by": str(got.get("accepted_by") or ""),
            "accepted_at": str(got.get("accepted_at") or "")}
    if not accepted(p):
        return {**base, "state": "changed" if got else "ask", "done": 0,
                "detail": tr("What it asks you to confirm changed: read it again to keep using "
                             "the Hebrew voice.") if got else
                tr("It waits until you confirm your use is non-commercial.")}
    if find() is not None:
        return {**base, "state": "ready", "done": total, "detail": tr("Ready.")}
    with _LOCK:
        st = dict(_INSTALL)
    if st.get("state") in ("installing", "failed"):
        return {**base, **st, "detail": tr("Downloading…") if st["state"] == "installing"
                else st.get("error") or tr("It could not be installed.")}
    return {**base, "state": "not_installed", "done": 0,
            "detail": tr("Confirmed, not downloaded yet.")}


# Installs the agreed voice unless it is installed already (the call's own voices first, when
#   they are not yet: the check says a sentence through them).
# Inputs: progress(done_bytes) as the files arrive.
# Returns: A line for the person.
# Errors: NotAccepted when the person has not said their use is non-commercial;
#   harness.runtime.toolchain_install.InstallError when voice input's engine is missing, a file
#   is not the pinned one, or the check sentence is not said. OSError and URLError propagate.
def install(progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install
    from harness.voice import runtime, speech

    p = pin()
    if not p:
        raise InstallError("refused: voice.speech.hebrew is not pinned completely")
    if not accepted(p):
        raise NotAccepted("refused: the person has not said their use is non-commercial")
    if find() is not None:
        return f"The Hebrew voice is installed at {home_dir(p)}"
    rt = runtime.find()
    if rt is None:
        raise InstallError(f"refused: voice input is not installed; {runtime.install_clause()}")
    if speech.find() is None:
        speech.install()
    dest = home_dir(p)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=f".{PREFIX}") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        done = 0
        for f in p["files"].values():
            def seen(n: int, base=done) -> None:
                if progress is not None:
                    progress(base + n)
            voice_install.fetch(str(f["url"]), home / str(f["to"]), int(f["size"]),
                                str(f["sha256"]).lower(), progress=seen)
            done += int(f["size"])
        code = p["files"]["g2p_code"]
        wheel = home / str(code["to"])
        with zipfile.ZipFile(wheel) as z:
            for name in code.get("unpack") or []:
                target = home / CODE / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(name))
        wheel.unlink()
        inst = _installed_at(home, p)
        if not all(x.exists() for x in inst.paths()):
            raise InstallError("refused: a pinned Hebrew file is missing")
        seconds = check(rt, speech.find(), inst)
        info = {"format": 1, "digest": digest(p), "versions": rt.versions,
                "model": {k: p.get(k) for k in ("name", "licence", "source")},
                "statement": {"sha256": statement_sha256()},
                "check": {"said": CHECK[1], "seconds": seconds}}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest(p) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"The Hebrew voice is installed at {dest}"


# Says CHECK with the Hebrew voice through these files, in the confined speech driver.
# Returns: the seconds said. Errors: InstallError when it is not said in Hebrew.
def check(rt, speech_inst, inst: Installed) -> float:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import speech
    from harness.voice.worker import WorkerError

    lang, words = CHECK
    v = next((x for x in speech.voices(usable=False) if x.engine == "hebrew"), None)
    if v is None or speech_inst is None:
        raise InstallError("refused: no Hebrew voice is pinned, or the call's voices are not "
                           "installed")
    try:
        sp = speech.Speaker(rt, speech_inst, supertonic=False, hebrew=inst)
        try:
            clips = list(sp.say(words, v, threading.Event(), lang=lang))
            langs = list(sp.said_langs)
            why = sp.worker.said()[-300:]
        finally:
            sp.close()
    except WorkerError as exc:
        raise InstallError(f"refused: the Hebrew voice could not be checked: {exc}") from None
    seconds = sum(len(c[2]) / 2 / max(1, c[1]) for c in clips)
    if seconds < 1.0 or not langs or lang not in langs:
        raise InstallError("refused: the Hebrew check sentence was not said "
                           + (f"({why.strip()})" if why.strip() else ""))
    return round(seconds, 2)


# Starts installing in the background. Returns: its state.
def start_install() -> dict:
    p = pin()
    total = _total(p) if p else 0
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

    threading.Thread(target=work, name="voice-hebrew-install", daemon=True).start()
    return state()
