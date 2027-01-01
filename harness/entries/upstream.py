# harness/entries/upstream.py
# Purpose: A pinned upstream source: a catalog entry's (catalog_upstream/<id>/, or
#   nonfree_upstream/<id>/ under a licence that is not free) or that of an
#   open-source project Haskap itself runs on (system_upstream/<id>/: the voice engine, the
#   workflow host, FFmpeg, the machines layer). Its record
#   (.haskap-upstream.json: repository, commit, tag, licence, when it was imported, and
#   the hash of the whole tree) and the tree hash itself, so a copy that was edited by
#   anyone, in any file, is found and refused.
# Used by: harness.entries.registry, harness.entries.install, scripts/upstream_import.py,
#   scripts/upstream_restore.py, tests/entries/test_upstream_root.py.
#
# The repository keeps only each entry's record; the source itself is fetched at the
# pinned commit (``fetch``) and accepted only when its tree hash equals the record's
# (``restore``), so a copy restored on any computer is the one that was imported. When the
# original repository cannot serve the pinned commit any more (deleted, force-pushed) and a
# mirror is set (harness.runtime.mirror), the same commit is fetched from the mirror, and
# accepted by the same tree hash.
#
# A vendor with no licensed repository at all (Google's Android SDK: programs published
# only as downloads, under the vendor's own terms) has a "vendor terms" record instead
# (VENDOR_TERMS, only in nonfree_upstream/): the terms' URL, how the terms' text is taken from
# that page (``extract``: the page whole, or the text of one XML or HTML element), the sha256 of that
# text and the date the vendor gives it, and no commit. Its folder holds that text alone
# (TERMS.txt), fetched from the URL by ``restore`` and kept only when its sha256 is the record's:
# the terms an entry is used under are the ones pinned, and a vendor who changes them is found
# (the restore is refused), never followed. scripts/upstream_import.py --vendor-terms writes one.
#
# The tree hash covers every regular file and symlink under the folder except the record
# (sorted relative path, file mode's executable bit, and the sha256 of the content or the
# link target), so it does not depend on the order files were written or on timestamps.

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from harness.entries import file_lock as entry_lock
from harness.platform import native
from harness.runtime import file_lock

# The tree hash (harness/platform/shared/native/src/entries/upstream.rs). None only where a checkout's
# sources are restored before the library is built (scripts/upstream_restore.py, a maintainer's and
# CI's first step): tree_sha256 then works it out itself, the same.
try:
    _RULES = native.part("upstream")
except ImportError:
    _RULES = None

RECORD = ".haskap-upstream.json"
# Windows only, beside the record: what git says each path that is not a plain file is
# ("exec" or "link"), written when the source is fetched. Windows has no executable bit and
# checks a symlink out as a file holding its target, so tree_sha256 takes these kinds from here;
# the content is still read from disk, and a kind given wrongly gives another hash (refused).
MODES = ".haskap-modes.json"
# The folders of pinned sources, in the checkout: the catalog entries' under free licences,
# Haskap's own, and the catalog entries' under licences that are not free (Debian's non-free
# area: carried under their own licences, which allow redistribution, and not part of Haskap;
# harness.entries.areas decides which licence is free).
CATALOG = "catalog_upstream"
SYSTEM = "system_upstream"
NONFREE = "nonfree_upstream"
# Set by the app's launcher to a folder in its data, where a bundled checkout that keeps only
# the record has the record copied and the source fetched beside it. Defined here (this module
# is free of third-party imports) so bootstrap-stage code — scripts/upstream_restore.py, run
# before the environment has PyYAML — can read it without importing harness.entries.registry.
# harness.entries.registry re-exports it.
UPSTREAM_ROOT_ENV = "HASKAP_UPSTREAM_ROOT"
FOLDERS = (CATALOG, SYSTEM, NONFREE)
FIELDS = ("repo", "commit", "tag", "licence", "imported", "tree_sha256")
# The kind of a vendor terms record (see the header) and the fields of its "terms".
VENDOR_TERMS = "vendor-terms"
TERMS_FIELDS = ("url", "extract", "file", "sha256", "date")
# The most a terms page may be (a licence page is tens of kilobytes; Google's
# repository2-3.xml under a megabyte).
MAX_TERMS_PAGE = 16 << 20


# Returns: The sha256 of the tree under ``root`` as described above.
# Errors: OSError when a file cannot be read; ValueError for a special file (a device,
#   a socket, a FIFO), which no upstream copy may contain.
def tree_sha256(root: Path) -> str:
    # (On several cores in Rust: each launch of a skill pack hashes its source, thousands of files.)
    root = Path(root)
    if _RULES is not None:
        return _RULES.tree_sha256(root, [RECORD, MODES],
                                  _modes(root) if sys.platform == "win32" else None)
    top = os.path.join(root, "")
    rows: list[tuple[str, str, str]] = []
    kinds = _modes(root) if sys.platform == "win32" else None
    for here, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in [*filenames, *(d for d in dirnames if os.path.islink(os.path.join(here, d)))]:
            p = os.path.join(here, name)
            rel = p[len(top):]
            if kinds is not None:
                rel = rel.replace(os.sep, "/")
            if rel in (RECORD, MODES):
                continue
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                rows.append((rel, "link", hashlib.sha256(
                    os.fsencode(os.readlink(p))).hexdigest()))
            elif stat.S_ISREG(st.st_mode):
                if kinds is None:
                    mode = "exec" if st.st_mode & 0o111 else "file"
                else:
                    # Windows: the kind git gave it (MODES); a link there is a file holding
                    # its target, which is what a link's row hashes.
                    mode = kinds.get(rel, "file")
                with open(p, "rb", buffering=0) as f:
                    if st.st_size < 1 << 20:
                        digest = hashlib.sha256(f.readall()).hexdigest()
                    else:
                        digest = hashlib.file_digest(f, "sha256").hexdigest()
                rows.append((rel, mode, digest))
            else:
                raise ValueError(f"{p}: not a regular file or a symlink")
    h = hashlib.sha256()
    for rel, mode, digest in sorted(rows):
        h.update(f"{rel}\0{mode}\0{digest}\n".encode())
    return h.hexdigest()


# Returns: The kinds MODES records in ``root`` ({path: "exec" | "link"}), {} when there is none.
# Errors: ValueError when it is there but not such a mapping.
def _modes(root: Path) -> dict[str, str]:
    path = Path(root) / MODES
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(
            isinstance(k, str) and v in ("exec", "link") for k, v in data.items()):
        raise ValueError(f"{path}: not a mapping of paths to exec or link")
    return data


# Writes MODES in ``work`` from its git index (before its .git is removed): each path git holds
# as executable (100755) or a symlink (120000) that is checked out.
def _write_modes(work: Path, git) -> None:
    kinds = {}
    for row in git("ls-files", "-s", "-z").split("\0"):
        if not row:
            continue
        meta, rel = row.split("\t", 1)
        mode = meta.split(" ", 1)[0]
        kind = {"100755": "exec", "120000": "link"}.get(mode)
        if kind and os.path.lexists(work / rel):
            kinds[rel] = kind
    (work / MODES).write_text(json.dumps(kinds, indent=1, sort_keys=True) + "\n",
                              encoding="utf-8")


# Returns: The record in ``root``.
# Errors: ValueError when it is missing, not JSON, or lacks a field.
def read_record(root: Path) -> dict:
    path = Path(root) / RECORD
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: no readable upstream record ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: the upstream record is not a JSON object")  # noqa: TRY004
    terms = data.get("kind") == VENDOR_TERMS
    # A vendor terms record has no commit (there is no repository): its terms are its pin.
    missing = [f for f in FIELDS if not data.get(f) and f != "tag"
               and not (terms and f == "commit")]
    if terms:
        t = data.get("terms") if isinstance(data.get("terms"), dict) else {}
        missing += [f"terms.{f}" for f in TERMS_FIELDS if not t.get(f)]
        if data.get("commit"):
            missing.append("no commit (a vendor terms record has none)")
    elif data.get("kind"):
        raise ValueError(f"{path}: no such kind of upstream record: {data.get('kind')!r}")
    if missing:
        raise ValueError(f"{path}: upstream record lacks {', '.join(missing)}")
    return data


# Writes the vendor terms record for ``root``, which already holds the terms' text (written by
#   ``place_terms``), with its tree hash computed now. ``terms``: {"url", "extract", "file",
#   "sha256", "date"}.
# Returns: The record written.
def write_terms_record(root: Path, *, terms: dict, licence: str, imported: str) -> dict:
    record = {"kind": VENDOR_TERMS, "repo": terms["url"], "commit": "", "tag": terms["date"],
              "licence": licence, "imported": imported,
              "terms": {k: terms[k] for k in TERMS_FIELDS},
              "tree_sha256": tree_sha256(root)}
    (Path(root) / RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8",
                                     newline="\n")      # (LF, as it is committed, on Windows too)
    return record


# Returns: The text ``extract`` takes from page ``page`` (bytes), as bytes: the page whole
#   ({"whole": true}), or the text of the one XML element of tag "xml_element" whose id
#   attribute is "id" (Google's <license id="android-sdk-license"> in repository2-3.xml).
# Errors: ValueError when the extract is not one of those, or does not find exactly one.
def extract_terms(page: bytes, extract: dict) -> bytes:
    if extract == {"whole": True}:
        return page
    if set(extract) in ({"xml_element", "id"}, {"xml_element", "id", "lines"}):
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(page)
        except ET.ParseError as exc:
            raise ValueError(f"the terms page is not XML: {exc}") from exc
        found = [el for el in root.iter(str(extract["xml_element"]))
                 if el.get("id") == str(extract["id"])]
        if len(found) != 1:
            raise ValueError(f"the terms page has {len(found)} <{extract['xml_element']} "
                             f"id={extract['id']!r}> elements, not one")
        if extract.get("lines") is True:
            # The element's whole text, a line per piece of text in it (MotherDuck's terms in
            # its page's <main id="main-content">, whose banner and build id change around it).
            return ("\n".join(t.strip() for t in found[0].itertext() if t.strip())
                    + "\n").encode("utf-8")
        if "lines" in extract:
            raise ValueError(f"a terms extract's lines is true: {extract!r}")
        return (found[0].text or "").encode("utf-8")
    if set(extract) == {"html_element", "attr", "value"}:
        return _html_terms(page, str(extract["html_element"]), str(extract["attr"]),
                           str(extract["value"]))
    raise ValueError(f"no such terms extract: {extract!r} (whole; xml_element and id, with "
                     "lines; or html_element, attr and value)")


# The HTML elements that end a line of a terms page's text (html_element extracts).
_HTML_BLOCKS = frozenset({"address", "article", "aside", "blockquote", "br", "dd", "div", "dl",
                          "dt", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
                          "li", "main", "nav", "ol", "p", "pre", "section", "table", "td", "th",
                          "tr", "ul"})


# Returns: The text of the one element ``tag`` of HTML page ``page`` whose attribute ``attr``
#   has ``value`` among its space-separated words (Unity's terms in the one
#   <div data-block-type="mangoRichText"> of its page; Epic's Unreal Engine EULA in its page's
#   <div class="eula-key-body ...">, whose scripts, styles and build ids change around it), as
#   UTF-8 bytes: a line per paragraph, heading, list item or other block in it, runs of white
#   space as one space, no empty lines, ending in a newline. Nothing in it is run.
# Errors: ValueError when the page has no such element or more than one.
def _html_terms(page: bytes, tag: str, attr: str, value: str) -> bytes:
    from html.parser import HTMLParser

    class Terms(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.found = 0
            self.depth = 0
            self.lines: list[str] = []
            self.line: list[str] = []
            self.skip = 0

        def _end_line(self) -> None:
            text = " ".join("".join(self.line).split())
            if text:
                self.lines.append(text)
            self.line = []

        def handle_starttag(self, t, attrs) -> None:
            if self.depth == 0:
                if t == tag and value in (dict(attrs).get(attr) or "").split():
                    self.found += 1
                    if self.found == 1:
                        self.depth = 1
                return
            if t == tag:
                self.depth += 1
            if t in ("script", "style", "template"):
                self.skip += 1
            if t in _HTML_BLOCKS:
                self._end_line()

        def handle_startendtag(self, t, attrs) -> None:
            if self.depth and t in _HTML_BLOCKS:
                self._end_line()

        def handle_endtag(self, t) -> None:
            if self.depth == 0:
                return
            if t in ("script", "style", "template") and self.skip:
                self.skip -= 1
            if t in _HTML_BLOCKS:
                self._end_line()
            if t == tag:
                self.depth -= 1
                if self.depth == 0:
                    self._end_line()

        def handle_data(self, data) -> None:
            if self.depth and not self.skip:
                self.line.append(data)

    p = Terms()
    p.feed(page.decode("utf-8", errors="strict"))
    p.close()
    if p.found != 1:
        raise ValueError(f"the terms page has {p.found} <{tag} {attr}~={value!r}> elements, "
                         "not one")
    if p.depth:
        p._end_line()
    return ("\n".join(p.lines) + "\n").encode("utf-8")


# Returns: The terms text's file name for ``extract``.
def terms_file(extract: dict) -> str:
    return "TERMS.txt"


# Fetches ``url`` (https only, at most MAX_TERMS_PAGE) and takes its terms text (extract_terms).
# Returns: The text, as bytes.
# Errors: ValueError for a URL that is not https, a page too big, or an extract that does not
#   find its text; OSError (urllib's URLError) when it cannot be fetched.
def fetch_terms(url: str, extract: dict) -> bytes:
    import urllib.request

    if not url.startswith("https://"):
        raise ValueError(f"a terms URL is https: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "Haskap-installer"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        page = resp.read(MAX_TERMS_PAGE + 1)
    if len(page) > MAX_TERMS_PAGE:
        raise ValueError(f"the terms page at {url} is larger than {MAX_TERMS_PAGE} bytes")
    return extract_terms(page, extract)


# Writes terms text ``text`` into folder ``work`` as its terms file (terms_file).
# Returns: (the file's name, the text's sha256).
def place_terms(work: Path, extract: dict, text: bytes) -> tuple[str, str]:
    name = terms_file(extract)
    (Path(work) / name).write_bytes(text)
    return name, hashlib.sha256(text).hexdigest()


# Writes the record for ``root`` with its tree hash computed now. ``paths``: for a copy of
#   only part of the repository (scripts/upstream_import.py --keep), the paths it holds, recorded
#   so the copy says it is a part (each file in it is still byte for byte upstream's).
# Returns: The record written.
def write_record(root: Path, *, repo: str, commit: str, tag: str, licence: str,
                 imported: str, paths: tuple[str, ...] = ()) -> dict:
    record = {"repo": repo, "commit": commit, "tag": tag, "licence": licence,
              "imported": imported, "tree_sha256": tree_sha256(root),
              **({"paths": sorted(paths)} if paths else {})}
    (Path(root) / RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8",
                                     newline="\n")      # (LF, as it is committed, on Windows too)
    return record


# Returns: Why the copy in ``root`` is not the pinned upstream ``commit`` unchanged, or "".
def refusal(root: Path, commit: str) -> str:
    try:
        record = read_record(root)
    except ValueError as exc:
        return str(exc)
    if record["commit"] != commit:
        return (f"{root}: holds upstream commit {record['commit'][:12]}, the manifest pins "
                f"{commit[:12]}")
    if missing_source(root):
        # (A non-free part of a free entry is nonfree_upstream/<entry>/<part>.)
        part = Path(root).parent.parent.name == NONFREE
        flag = "--non-free " if part else {SYSTEM: "--system ", NONFREE: "--non-free "}.get(
            Path(root).parent.name, "")
        name = f"{Path(root).parent.name}/{Path(root).name}" if part else Path(root).name
        return (f"{root}: its source is not fetched yet (scripts/upstream_restore.py "
                f"{flag}{name}, or `harness entries install`, fetches it)")
    try:
        now = tree_sha256(root)
    except (OSError, ValueError) as exc:
        return f"{root}: cannot be hashed ({exc})"
    if now != record["tree_sha256"]:
        return f"{root}: changed since it was imported (tree hash differs)"
    return ""


# Fetches exactly ``commit`` of ``repo`` into the empty folder ``work`` (only ``keep``'s
# paths when given: a blobless fetch and a sparse checkout), then removes its .git. Only
# when ``repo`` cannot serve it (gone, force-pushed, the commit not found) and a mirror is
# set (harness.runtime.mirror) is the same commit fetched from the mirror instead; it must
# be that exact commit either way, and a caller checks its tree hash the same way.
# ``use_mirror`` False (scripts/upstream_import.py: an import is from the original only)
# never asks the mirror.
# Returns: Where it came from: "upstream" or "mirror".
# Errors: ValueError when the commit fetched is another, or a kept path is not in it;
#   subprocess.CalledProcessError from git (the original's error when no mirror is set).
def fetch(repo: str, commit: str, work: Path, keep: tuple[str, ...] = (), *,
          use_mirror: bool = True) -> str:
    from harness.runtime import mirror

    try:
        _fetch_from(repo, commit, work, keep)
        return "upstream"
    except (ValueError, subprocess.CalledProcessError) as first:
        alt = mirror.git_url() if use_mirror else ""
        if not alt:
            raise
        why = (first.stderr or "").strip()[-300:] if isinstance(
            first, subprocess.CalledProcessError) else str(first)
    for p in list(Path(work).iterdir()):         # what the failed fetch left
        if p.is_dir() and not p.is_symlink():
            file_lock.rmtree(p)
        else:
            p.unlink()
    try:
        # A mirror served as plain files (no smart protocol) cannot give a shallow copy:
        # then the commit is fetched with its history.
        _fetch_from(alt, commit, work, keep, shallow_first=True)
    except (ValueError, subprocess.CalledProcessError) as second:
        detail = (second.stderr or "").strip()[-300:] if isinstance(
            second, subprocess.CalledProcessError) else str(second)
        raise ValueError(f"{repo} could not serve {commit[:12]} ({why or 'git failed'}), and "
                         f"neither could the mirror {alt} ({detail or 'git failed'})") from second
    return "mirror"


# Fetches ``commit`` of ``repo`` into the empty folder ``work`` as ``fetch`` describes.
# ``shallow_first``: when the shallow (or blobless) fetch fails, fetches it again with its
# history, as a mirror served as plain files needs.
def _fetch_from(repo: str, commit: str, work: Path, keep: tuple[str, ...] = (),
                shallow_first: bool = False) -> None:
    from harness.runtime.run_env import subprocess_env

    # Checked out as the repository's own checkout gives it, whatever this computer's git
    # settings say: its .gitattributes apply as they do anywhere (impeccable's `*.cmd text
    # eol=crlf` gives its launchers CRLF, and its pinned tree holds them so), but not this
    # computer's own line-end conversion (Git for Windows turns line ends into CRLF by default)
    # nor Git LFS's (any git with git-lfs installed puts the large files a .gitattributes gives
    # to Git LFS in place of the small pointer files the commit holds: vhs's GIFs, Roo Code's
    # demo): either would give another tree than the pinned one. It also refuses paths past
    # Windows' old 260 characters unless core.longpaths says otherwise.
    def git(*a: str) -> str:
        return subprocess.run(["git", "-c", "core.autocrlf=false",
                               "-c", "core.eol=lf", "-c", "core.longpaths=true",
                               "-C", str(work), *a], check=True,
                              env={**subprocess_env(harness_tools=False),
                                   "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"},
                              capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()

    git("init", "-q")
    git("remote", "add", "origin", repo)
    shallow = ["--depth", "1", *(["--filter=blob:none"] if keep else [])]
    try:
        git("fetch", "-q", *shallow, "origin", commit)
    except subprocess.CalledProcessError:
        if not shallow_first:
            raise
        git("fetch", "-q", "origin", commit)
    if keep:
        git("sparse-checkout", "set", "--no-cone", *(f"/{k}" for k in keep))
    git("checkout", "-q", "FETCH_HEAD")
    missing = [k for k in keep if not (work / k).exists()]
    if missing:
        raise ValueError(f"not in {commit[:12]}: {', '.join(missing)}")
    got = git("rev-parse", "HEAD")
    if got != commit:
        raise ValueError(f"fetched {got}, not {commit}")
    if sys.platform == "win32":
        _write_modes(work, git)
    file_lock.rmtree(work / ".git")


# Returns: Whether ``root`` holds its record and nothing else (its source not fetched yet).
def missing_source(root: Path) -> bool:
    # (By plain names, not Paths: the Catalog asks it of every entry.)
    root = os.fspath(root)
    try:
        is_file = stat.S_ISREG(os.stat(os.path.join(root, RECORD)).st_mode)
    except (OSError, ValueError) as exc:
        if isinstance(exc, ValueError) or exc.errno in _NOT_THERE:
            return False
        raise
    return is_file and all(name in (RECORD, *SHIPPED_BESIDE_RECORD) for name in os.listdir(root))


# What the system answers of a path that leads to no file (Path.is_file()).
_NOT_THERE = (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP)


# Files Haskap's own checkout keeps beside a record (Codex's pnpm lockfile, which its npm
# install reads), so a folder holding only these still holds no fetched source.
SHIPPED_BESIDE_RECORD = ("pnpm-lock.yaml",)


# Moves the folder ``src`` to ``dst`` (which must not exist): a rename where the filesystem
# allows one; where it answers EXDEV (another filesystem, or overlayfs moving a folder from an
# image's lower layer, as in a container) a copy, symlinks kept, then the original removed.
# Errors: OSError.
def move_dir(src: Path, dst: Path) -> None:
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "already there", str(dst))
    try:
        # (file_lock.replace: tried again for a moment on Windows while a scanner holds it.)
        file_lock.replace(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copytree(src, dst, symlinks=True)
        file_lock.rmtree(src)


# Restores ``root``'s source from its record: fetched at the recorded commit (and paths),
# accepted only when its tree hash equals the record's, then put in place beside the
# record. A copy already unchanged is left alone.
# Returns: A line for the person.
# Errors: ValueError for a record that is missing or does not match what was fetched;
#   subprocess.CalledProcessError from git; OSError.
def restore(root: Path) -> str:
    return restore_from(root)[0]


# Restores ``root`` as ``restore`` does.
# Returns: (the line for the person, where the source came from: "upstream", "mirror", or
#   "" when the copy was already unchanged and nothing was fetched).
# Errors: As ``restore``.
def restore_from(root: Path) -> tuple[str, str]:
    root = Path(root)
    # One restore of a source at a time, in every process (its lock beside it): an
    # install, a run and scripts/upstream_restore.py can all ask for the same source
    # at once, and two of them staging and swapping the same folder delete each
    # other's work. Whoever waits finds it restored and fetches nothing.
    with entry_lock.held(root.parent / f".lock-{root.name}"):
        return _restore_locked(root)


# The folders an earlier restore of ``root`` may have left beside it: its staging
# (``restoring``) and the folder it renamed aside (``replaced``), each restore's own
# uniquely named, and the fixed names restores used before they were.
def _leftovers(root: Path, kind: str) -> list[Path]:
    if not root.parent.is_dir():
        return []
    found = [p for p in root.parent.iterdir()
             if p.name == f"{root.name}.{kind}"
             or p.name.startswith(f".{root.name}.{kind}-")]
    return sorted(found, key=lambda p: p.lstat().st_mtime, reverse=True)


# Puts ``root`` back as it was before a restore that was killed part-way, and removes
# what it left. The swap renames the old folder aside and the staged one in; killed
# between the two, ``root`` is missing and the old tree stands beside it under a
# replaced name, its record with it: the newest such folder with a readable record
# is renamed back, and the restore then goes on from there. Killed after the staged
# folder was renamed in, or before the swap began, ``root`` stands and the staging
# and replaced folders beside it are only leftovers. Held under the restore lock, so
# none of them is another restore's live work.
def _recover(root: Path) -> None:
    if not root.exists() and not root.is_symlink():
        for left in _leftovers(root, "replaced"):
            try:
                read_record(left)
            except ValueError:
                continue
            move_dir(left, root)
            break
        else:
            # No old folder to put back: a staged tree that was checked whole
            # against its record before the swap is the pinned source itself.
            for left in _leftovers(root, "restoring"):
                try:
                    record = read_record(left)
                    whole = tree_sha256(left) == record["tree_sha256"]
                except (OSError, ValueError):
                    continue
                if whole:
                    move_dir(left, root)
                    break
    for kind in ("restoring", "replaced"):
        for left in _leftovers(root, kind):
            if left.is_dir() and not left.is_symlink():
                file_lock.rmtree(left, ignore_errors=True)
            else:
                left.unlink(missing_ok=True)


def _restore_locked(root: Path) -> tuple[str, str]:
    _recover(root)
    record = read_record(root)
    pin = record["commit"][:12] or f"its terms of {record.get('tag') or '?'}"
    if refusal(root, record["commit"]) == "":
        return f"{root.name}: unchanged at {pin}", ""
    with file_lock.temporary_folder(prefix="upstream-restore-") as tmp:
        work = Path(tmp) / "src"
        work.mkdir()
        if record.get("kind") == VENDOR_TERMS:
            # A vendor's terms: fetched from its page and kept only when the text is the pinned
            # text (terms the vendor has changed are refused here, never followed).
            t = record["terms"]
            name, digest = place_terms(work, t["extract"], fetch_terms(t["url"], t["extract"]))
            if name != t["file"] or digest != t["sha256"]:
                raise ValueError(f"{root.name}: the terms at {t['url']} are not the pinned "
                                 f"text (sha256 {digest[:12]}, pinned {t['sha256'][:12]}): "
                                 "the vendor may have changed them")
            source = "upstream"
        else:
            source = fetch(record["repo"], record["commit"], work,
                           tuple(record.get("paths") or ()))
        got = tree_sha256(work)
        if got != record["tree_sha256"]:
            raise ValueError(f"{root.name}: what {record['repo']} serves at "
                             f"{record['commit'][:12]} is not the pinned tree "
                             f"({got[:12]}, pinned {record['tree_sha256'][:12]})")
        shutil.copy2(root / RECORD, work / RECORD)
        # Staged beside ``root`` under a name of this restore's own, so the swap is
        # two renames on one filesystem and no other restore's staging is touched.
        staged = Path(tempfile.mkdtemp(prefix=f".{root.name}.restoring-",
                                        dir=str(root.parent)))
        old = None
        try:
            shutil.copytree(work, staged, symlinks=True, dirs_exist_ok=True)
            old = Path(tempfile.mkdtemp(prefix=f".{root.name}.replaced-",
                                         dir=str(root.parent)))
            old.rmdir()
            move_dir(root, old)
            try:
                move_dir(staged, root)
                # Its staging folder's access list (mkdtemp's, which inherits nothing on
                # Windows) given back for where it now is, so a jail's grant reaches it.
                if sys.platform == "win32":
                    from harness.platform.windows import windows_sandbox

                    windows_sandbox.inherit_again(str(root))
            except BaseException:
                # Never leave the source missing: the old folder goes back, and a
                # later restore recovers from there (or from the replaced folder,
                # if this process is killed before it can).
                if not root.exists():
                    move_dir(old, root)
                    old = None
                raise
            staged = None
            file_lock.rmtree(old, ignore_errors=True)
            old = None
        finally:
            if staged is not None:
                file_lock.rmtree(staged, ignore_errors=True)
            if old is not None and root.exists():
                file_lock.rmtree(old, ignore_errors=True)
    line = f"{root.name}: restored at {pin} (tree {record['tree_sha256'][:12]})"
    if source == "mirror":
        line += f", from Haskap's mirror: {record['repo']} could not serve it"
    return line, source


# Checks each pinned source in ``checkout``/system_upstream/ (the projects Haskap itself runs
# on). Haskap runs their pinned builds (config/toolchains.yaml, requirements.lock), not these
# copies, so a source not fetched yet is only noted; one fetched and changed, or a record that
# cannot be read, fails. A folder with no record at all is not one of them: git ignores the
# copies and tracks only their records, so it is what a source that has left Haskap left behind.
# Returns: (a line for the person, whether it passed) for each, in id order.
def system_check(checkout: Path) -> list[tuple[str, bool]]:
    folder = Path(checkout) / SYSTEM
    out: list[tuple[str, bool]] = []
    for root in sorted(p for p in folder.iterdir()
                       if p.is_dir() and (p / RECORD).exists()) if folder.is_dir() else ():
        try:
            record = read_record(root)
        except ValueError as exc:
            out.append((f"{SYSTEM}/{root.name}: {exc}", False))
            continue
        pin = f"{record['commit'][:12]}"
        if missing_source(root):
            note = (f"{SYSTEM}/{root.name}: pinned at {pin} (source not fetched; "
                    f"scripts/upstream_restore.py --system {root.name})")
            out.append((note, True))
            continue
        why = refusal(root, record["commit"])
        out.append((f"{SYSTEM}/{root.name}: {why or 'unchanged at ' + pin}", not why))
    return out
