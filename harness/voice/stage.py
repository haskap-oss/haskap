# harness/voice/stage.py
# Purpose: The voice call's stage: its pinned presentation tools (Excalidraw for Haskap's ink, reveal.js for its slide decks) installed on first use, and the words Haskap puts on it checked here: anchors (never coordinates), ink actions, cue marks in its speech, and a deck's Markdown outline, each within Haskap's caps.
# Used by: harness.voice.call (Haskap's stage actions and the cues of its turns),
#   harness.voice.call_tools (its stage tools), harness.voice.call_route (the install's state),
#   harness.ui.stage_view (the files it serves), tests/voice/.
#
# config/toolchains.yaml pins the tools (voice.stage.packages): each the project's own npm build,
# by its tarball's size and sha256, and the files kept from it (with its licence). Their sources
# are pinned, unmodified, in system_upstream/ (excalidraw, reveal-js). They are installed into
# install_root()/voice-stage-<digest>/<package>/... (the marker last), in the background the
# first time a call shows its stage; each tarball member is checked (a regular file under the
# package folder, no link, no path that leaves it) before it is written. Nothing updates itself.
#
# Haskap never gives coordinates: an anchor names what it means, and the page lays the ink out
# on it (page/voice_call.js): a plan's node ("node:gitleaks", "node:2"), a diff's lines
# ("lines:12-18", "lines:harness/x.py:12-18"), a diff's file ("file:harness/x.py"), a source of the
# report's Sources card ("source:3"), a step of the run's live graph ("node:gitleaks",
# "node:2", as a plan's), a block of a deliverable shown ("block:3": its third heading,
# paragraph, list item, table, picture or code block), a named region of what is shown
# ("region:top-left", "region:title"), a slide ("slide:3").

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tarfile
import tempfile
import threading
from pathlib import Path, PurePosixPath

from harness.runtime import file_lock, toolchains
from harness.voice import runtime

PREFIX = "voice-stage-"
LAYOUT = 1
SHAPES = ("circle", "box", "underline", "arrow", "point", "label")
REGIONS = ("top", "bottom", "left", "right", "center", "top-left", "top-right", "bottom-left",
           "bottom-right", "title")
EMBEDS = ("plan", "change", "run")
# How an embed shows its item: "" a simple diagram (the gist); "card" a picture of the real chat
#   card, made once when the deck is shown (the detail); "graph" the plan's real graph, as vector.
EMBED_FORMS = {"": EMBEDS, "card": EMBEDS, "graph": ("plan",)}
EMBED = re.compile(r"\[\[\s*embed\s+(\w+)(?:\s+(\w+))?\s*\]\]", re.IGNORECASE)
_ANCHOR = re.compile(r"^(?:node:[\w.-]{1,60}|lines:(?:[\w./-]{1,200}:)?\d{1,6}-\d{1,6}"
                     r"|line:(?:[\w./-]{1,200}:)?\d{1,6}|file:[\w./-]{1,200}|source:\d{1,2}"
                     r"|block:\d{1,3}"
                     r"|region:(?:" + "|".join(REGIONS) + r")|slide:\d{1,2})$")
CUE = re.compile(r"\[\[\s*([^\[\]]{1,300}?)\s*\]\]")


# Haskap gave something the stage does not take; the message says what, for Haskap to fix.
class StageError(ValueError):
    pass


# Returns: The voice.stage section ({} when none).
def declared() -> dict:
    return runtime.declared().get("stage") or {}


# Returns: The most ink actions Haskap may take in one turn, and the most slides in a deck.
def caps() -> tuple[int, int]:
    d = declared()
    return int(d.get("ink_per_turn") or 12), int(d.get("slides_per_deck") or 10)


# ---------------------------------------------------------------- anchors, ink and cues

# Returns: anchor, checked. Errors: StageError when it is not one the stage lays out.
def anchor(text: str) -> str:
    a = str(text or "").strip()
    if not _ANCHOR.match(a):
        raise StageError(f"{a!r} is not an anchor: name a plan node (node:gitleaks or node:2), "
                         "lines of the change (lines:12-18 or lines:<file>:12-18), a file of "
                         "the change (file:<path>), a source of the Sources card (source:3), a "
                         "block of the deliverable shown (block:3), "
                         "a region (region:" + "|".join(REGIONS)
                         + ") or a slide (slide:3); never coordinates")
    return a


# Returns: An ink action, checked: {"shape", "at", "to" (arrow), "label"}.
# Errors: StageError for a shape it does not draw, a bad anchor, an arrow with no "to".
def ink(shape: str, at: str, to: str = "", label: str = "") -> dict:
    shape = str(shape or "").strip().lower()
    if shape not in SHAPES:
        raise StageError(f"draw one of: {', '.join(SHAPES)}")
    out = {"shape": shape, "at": anchor(at), "label": str(label or "").strip()[:80]}
    if shape == "arrow":
        if not to:
            raise StageError("an arrow goes from an anchor to another (to)")
        out["to"] = anchor(to)
    if shape == "label" and not out["label"]:
        raise StageError("a label needs its words")
    return out


# Returns: The cue a mark's words give (the words inside [[ ]]), or None for words that are
#   not one: {"do": "slide", "slide"}, {"do": "clear"}, {"do": "ink", ...ink()}. Kinds:
#   "slide 3", "clear", "point node:x", "circle node:x", "box lines:3-9", "underline lines:12-18",
#   "label node:x 'words'", "arrow [from] node:a to node:b ['words']", each also after "draw".
def cue(words: str) -> dict | None:
    w = str(words or "").strip()
    w = re.sub(r"^draw\s+", "", w, flags=re.IGNORECASE)
    m = re.fullmatch(r"slide\s+(\d{1,2})", w, re.IGNORECASE)
    if m:
        return {"do": "slide", "slide": int(m.group(1))}
    if re.fullmatch(r"clear", w, re.IGNORECASE):
        return {"do": "clear"}
    m = re.fullmatch(r"(\w+)\s+(?:from\s+)?(\S+)(?:\s+to\s+(\S+))?"
                     r"(?:\s+(?:labell?ed\s+|saying\s+)?[\"'“‘](.{1,80}?)[\"'”’])?", w,
                     re.IGNORECASE)
    if not m:
        return None
    try:
        return {"do": "ink", **ink(m.group(1), m.group(2), m.group(3) or "", m.group(4) or "")}
    except StageError:
        return None


# Returns: text without its cue marks (what is said and what the chat keeps).
def strip_cues(text: str) -> str:
    out = CUE.sub(" ", str(text or ""))
    out = re.sub(r"[ \t]{2,}", " ", out)
    return re.sub(r" +([.,!?;:])", r"\1", out).strip()


# Returns: [(cues, words)]: text cut at its cue marks; each part's cues fire when its words
#   start to be said. Marks that are not cues are dropped.
def split_cues(text: str) -> list[tuple[list[dict], str]]:
    out: list[tuple[list[dict], str]] = []
    pending: list[dict] = []
    pos = 0
    for m in CUE.finditer(str(text or "")):
        words = text[pos:m.start()]
        if words.strip():
            out.append((pending, words))
            pending = []
        got = cue(m.group(1))
        if got is not None:
            pending.append(got)
        pos = m.end()
    tail = str(text or "")[pos:]
    if tail.strip() or pending:
        out.append((pending, tail))
    return out


# ---------------------------------------------------------------- decks

# Returns: {"title", "slides": [{"markdown", "notes"}], "markdown"} of a Markdown outline: a
#   "# Title" line, then slides, each starting with a "## heading" line or after a "---" line;
#   a slide's lines starting "Note:" are its speaker notes; "[[embed plan]]" (or change, run)
#   puts that item of the chat in the slide as a simple diagram, "[[embed plan card]]" (or
#   change card, run card) as a picture of its real card, "[[embed plan graph]]" as the plan's
#   graph (EMBED_FORMS).
# Errors: StageError with no title or slide, over the cap of slides, or a slide too long.
def deck(markdown: str) -> dict:
    _ink, most = caps()
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    title, slides, cur = "", [], None
    for ln in lines:
        if not title and re.match(r"^#\s+\S", ln):
            title = ln.lstrip("#").strip()[:120]
            continue
        if re.match(r"^\s*---\s*$", ln):
            if cur is not None and any(x.strip() for x in cur):
                slides.append(cur)
            cur = []
            continue
        if re.match(r"^##\s+\S", ln) and cur is not None and any(x.strip() for x in cur):
            slides.append(cur)
            cur = []
        if cur is None:
            if not ln.strip():
                continue
            cur = []
        cur.append(ln)
    if cur is not None and any(x.strip() for x in cur):
        slides.append(cur)
    if not title:
        raise StageError("a deck starts with its title: a line '# Title'")
    if not slides:
        raise StageError("a deck has at least one slide ('## heading' and its lines)")
    if len(slides) > most:
        raise StageError(f"a deck has at most {most} slides (this one has {len(slides)}): "
                         "keep it short")
    out = []
    for s in slides:
        body = [x for x in s if not x.lstrip().lower().startswith("note:")]
        notes = [x.split(":", 1)[1].strip() for x in s if x.lstrip().lower().startswith("note:")]
        text = "\n".join(body).strip()
        if len(text) > 900:
            raise StageError("each slide holds at most about 900 characters: a slide is a few "
                             "short lines")
        for m in EMBED.finditer(text):
            kind, form = m.group(1).lower(), (m.group(2) or "").lower()
            if kind not in EMBEDS:
                raise StageError(f"a slide embeds one of: {', '.join(EMBEDS)}")
            if form not in EMBED_FORMS:
                raise StageError(f"[[embed {kind}]] is the simple diagram, [[embed {kind} card]] "
                                 "the real card; [[embed plan graph]] the plan's graph")
            if kind not in EMBED_FORMS[form]:
                raise StageError("only the plan has a graph: [[embed plan graph]]")
        out.append({"markdown": text, "notes": " ".join(notes)[:600]})
    md = (f"# {title}\n\n" + "\n\n---\n\n".join(
        s["markdown"] + (f"\n\nNote: {s['notes']}" if s["notes"] else "") for s in out))
    return {"title": title, "slides": out, "markdown": md}


# ---------------------------------------------------------------- installing the tools

# Returns: The sha256 of the pins (the packages) and LAYOUT.
def digest(decl: dict | None = None) -> str:
    decl = declared() if decl is None else decl
    return hashlib.sha256(json.dumps({"layout": LAYOUT, "packages": decl.get("packages")},
                                     sort_keys=True).encode()).hexdigest()


def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


# Returns: The folder the tools are installed in, or None when they are not (files only).
def find() -> Path | None:
    decl = declared()
    if not decl.get("packages"):
        return None
    home = home_dir(decl)
    try:
        return home if (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == digest(decl) else None
    except OSError:
        return None


# Returns: What the tools download, in bytes.
def size() -> int:
    return sum(int(p.get("size") or 0) for p in (declared().get("packages") or {}).values())


_INSTALL: dict = {}
_LOCK = threading.Lock()


# Returns: {"state": "ready" | "installing" | "failed" | "not_installed", "detail", "done",
#   "total"}.
def state() -> dict:
    total = size()
    if find() is not None:
        return {"state": "ready", "detail": "", "done": total, "total": total}
    with _LOCK:
        st = dict(_INSTALL)
    if st:
        return {"total": total, "detail": st.get("error") or "Installing the stage's drawing "
                "and slide tools…", **st}
    return {"state": "not_installed", "done": 0, "total": total,
            "detail": "The stage's drawing and slide tools install the first time they are "
                      f"used (about {max(1, total // (1 << 20))} MB)."}


# Returns: The member of tarball t at "package/<rel>" for each kept path (a file, or every file
#   under a kept folder ending "/"), checked: regular files only, inside the package.
# Errors: ValueError for a kept path it does not hold, or a member that is not a plain file.
def _members(t: tarfile.TarFile, keep: list[str]) -> list[tuple[tarfile.TarInfo, str]]:
    out = []
    names = t.getmembers()
    for k in keep:
        found = False
        for m in names:
            rel = m.name[len("package/"):] if m.name.startswith("package/") else ""
            if not rel or not (rel == k or (k.endswith("/") and rel.startswith(k))):
                continue
            if rel.endswith(".map"):
                continue
            p = PurePosixPath(rel)
            if not m.isreg() or p.is_absolute() or ".." in p.parts:
                raise ValueError(f"{m.name} is not a plain file inside the package")
            out.append((m, rel))
            found = True
        if not found:
            raise ValueError(f"the package holds no {k}")
    return out


# Installs the pinned tools unless they are installed. Inputs: progress(done_bytes).
# Returns: A line for the person. Errors: harness.runtime.toolchain_install.InstallError when a
#   tarball is not the pinned one or not as pinned (nothing is installed); URLError, OSError.
def install(progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install

    decl = declared()
    pkgs = decl.get("packages") or {}
    if not pkgs:
        raise InstallError("refused: config/toolchains.yaml pins no stage tools")
    if find() is not None:
        return f"The stage's tools are installed at {home_dir(decl)}"
    dest = home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".voice-stage-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        for pid, p in pkgs.items():
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", str(pid)):
                raise InstallError(f"refused: {pid!r} is not a package name")
            tgz = Path(tmp) / f"{pid}.tgz"
            base = done
            voice_install.fetch(str(p["url"]), tgz, int(p["size"]), str(p["sha256"]).lower(),
                                progress=(lambda got, b=base: progress(b + got))
                                if progress else None)
            done += int(p["size"])
            try:
                with tarfile.open(tgz, "r:gz") as t:
                    for m, rel in _members(t, list(p.get("keep") or [])):
                        target = home / pid / rel
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with t.extractfile(m) as src, open(target, "wb") as out:
                            shutil.copyfileobj(src, out)
            except (ValueError, tarfile.TarError) as exc:
                raise InstallError(f"refused: {p.get('name') or pid}: {exc}") from None
            tgz.unlink()
        (home / runtime.INFO).write_text(json.dumps(
            {"format": 1, "digest": digest(decl), "packages": {
                k: {"name": v.get("name"), "licence": v.get("licence"), "url": v.get("url")}
                for k, v in pkgs.items()}}, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest(decl) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"The stage's tools are installed at {dest}"


# Starts installing the tools in the background (once). Returns: the state.
def start_install() -> dict:
    if find() is not None:
        return state()
    with _LOCK:
        if _INSTALL.get("state") == "installing":
            return state()
        _INSTALL.clear()
        _INSTALL.update(state="installing", done=0, error="")

    def seen(n: int) -> None:
        with _LOCK:
            _INSTALL["done"] = n

    def work() -> None:
        from harness.voice import choices

        try:
            install(progress=seen)
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _INSTALL.update(state="failed", error=choices._plain(exc))
            return
        with _LOCK:
            _INSTALL.clear()

    threading.Thread(target=work, name="voice-stage-install", daemon=True).start()
    return state()
