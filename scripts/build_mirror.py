#!/usr/bin/env python3
# scripts/build_mirror.py
# Purpose: Plans, and on request builds, a local mirror of what the catalog pins that could
#   disappear upstream: each entry's exact pinned upstream commit with its original history
#   (one bare git repository, an annotated tag per pin), and its at-risk release files
#   (GitHub release assets, dated builds, vendor downloads, Hugging Face files, TeX archive
#   files, Ubuntu .debs), each kept under its sha256 with a manifest naming its file, sha256,
#   size, original URL and licence. Nothing is published or pushed: the owner publishes the
#   folder later (to a repository of its own), and installers fall back to it only when an
#   original is gone (harness.runtime.mirror), checking it against the same pins.
# Used by: the owner, before publishing a mirror; tests/entries/test_mirror.py.
#
#   .venv/bin/python scripts/build_mirror.py [--dry-run] [--only ID ...] [--no-probe]
#   .venv/bin/python scripts/build_mirror.py --build [--only ID ...] [--out DIR]
#
# --dry-run (the default) plans everything and prints what would be mirrored, with sizes
# (from the pins, else asked of each host without downloading: an HTTP HEAD, GitHub's
# repository size, `git ls-remote` for whether the pinned tag still names the commit).
# --build writes the mirror into --out, a folder outside this repository (default under
# /var/tmp): upstream-mirror.git (bare; its tags are the only refs, no remote is ever
# added), files/<sha256> (and files/SHA256SUMS) and manifest.json. --only limits either to
# some entries ("toolchains" names the pins of config/toolchains.yaml and
# config/sandbox_tools.yaml).
#
# Upstream commits are fetched from the original repository unchanged: their ids, authors
# and licence files are what upstream published (a commit id is the hash of all of it), and
# nothing is ever rewritten. Each tag's message names the original repository, its authors
# and licence and the pinned tag, says it is an unmodified mirror kept so that Haskap's pin
# stays installable, and claims no authorship.
#
# Every item is decided by its licence (LICENCE_RULES, first match): "mirror", "registry"
# (a permanent registry: PyPI, npm, crates.io, NuGet; listed, never copied), "refused" (its
# terms do not allow redistribution: nothing is copied; the reason is recorded in the
# manifest and the entry's tag message) or "held" (not decided: nothing is copied until the
# owner decides). A copyleft item (GPL, LGPL, AGPL, MPL, EPL) records where its
# corresponding source is, and its source is mirrored beside it where upstream publishes
# one at a fixed address (an Ubuntu source package, Blender's source archive). A strong
# copyleft package an entry's Python lockfile installs from PyPI (whose wheels are listed,
# never copied) has its corresponding source mirrored too, each archive pinned by its sha256
# in REGISTRY_SOURCES (PyMuPDF, AGPL-3.0, and the MuPDF it is built from: every version the
# catalog's lockfiles pin), so its source stays available with the pin.

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.entries import registry, upstream
from harness.runtime import mirror

DEFAULT_OUT = Path("/var/tmp/haskap-mirror")
USER_AGENT = "Haskap-mirror-builder"
TAGGER = "Haskap mirror <mirror@haskap.invalid>"
# GitHub's limits for a release's assets, the likely place the files are published.
ASSET_LIMIT = 2 << 30
ASSETS_PER_RELEASE = 1000

REGISTRY_HOSTS = ("registry.npmjs.org", "files.pythonhosted.org", "pypi.org",
                  "static.crates.io", "crates.io", "api.nuget.org", "conda.anaconda.org")
COPYLEFT = re.compile(r"GPL|MPL|EPL")
_DATED = re.compile(r"nightly|\d{4}-\d{2}-\d{2}|/\d{8}/")

GOOGLE_CFT = ("Google's own build of Chrome (Chrome for Testing), offered for download under "
              "Google's terms, which grant no right to redistribute the build; its "
              "LICENSE.headless_shell lists only the open-source parts inside it. Haskap's "
              "notices already say it is downloaded at install, not redistributed")

# One licence decision: the URL pattern it covers, the licence, what is done ("mirror",
# "registry", "refused" or "held"), why (for one not mirrored), and where its corresponding
# source is (for a copyleft one).
@dataclass(frozen=True)
class Rule:
    pattern: str
    licence: str
    status: str = "mirror"
    reason: str = ""
    source: str = ""


# The licence decisions, first match first. An entry's own GitHub release (its repository's
# /releases/download/) takes the entry's licence when no rule matches first; anything else
# is "held".
LICENCE_RULES: tuple[Rule, ...] = (
    Rule(r"^https://registry\.npmjs\.org/@anthropic-ai/claude-code", "proprietary",
         "refused", ("Anthropic's proprietary program (its Commercial Terms): run as "
                     "published, never copied")),
    Rule(r"^https://(" + "|".join(re.escape(h) for h in REGISTRY_HOSTS) + r")/",
         "per package", "registry", "permanent registry, not mirrored"),
    Rule(r"^https://cdn\.playwright\.dev/.*chrome-headless-shell",
         "Google Chrome for Testing terms", "refused", GOOGLE_CFT),
    Rule(r"^https://dl\.google\.com/", "Google Chrome Terms of Service", "refused",
         ("Google Chrome: not pinned (Google serves only its current build) and under "
          "Google's terms, which grant no right to redistribute it")),
    Rule(r"^https://nodejs\.org/dist/", "MIT"),
    Rule(r"^https://github\.com/BurntSushi/ripgrep/", "Unlicense OR MIT"),
    Rule(r"^https://github\.com/dolthub/dolt/", "Apache-2.0"),
    Rule(r"^https://github\.com/gastownhall/beads/", "MIT"),
    Rule(r"^https://github\.com/godotengine/godot-builds/", "MIT"),
    Rule(r"^https://github\.com/rstudio/tinytex-releases/",
         "GPL-2.0-or-later AND LPPL-1.3c (TeX Live's free licences)",
         source=("TinyTeX's scripts: https://github.com/rstudio/tinytex at the release tag; "
                 "TeX Live's sources: https://tug.org/texlive/svn/ (TeX Live 2026)")),
    Rule(r"^https://ftp\.math\.utah\.edu/pub/tex/historic/", "LPPL-1.3c or GPL (per package)",
         source="each archive is the TeX package's own source"),
    Rule(r"^https://github\.com/tesseract-ocr/tessdata_fast/", "Apache-2.0"),
    Rule(r"^https://github\.com/thewh1teagle/kokoro-onnx/releases/download/model-files",
         "Apache-2.0 (Kokoro-82M, hexgrad)"),
    Rule(r"^https://(github\.com|raw\.githubusercontent\.com)/vale-cli/proselint/",
         "BSD-3-Clause"),
    Rule(r"^https://(github\.com|raw\.githubusercontent\.com)/vale-cli/", "MIT"),
    Rule(r"^https://huggingface\.co/docling-project/docling-layout-heron/", "Apache-2.0"),
    Rule(r"^https://huggingface\.co/docling-project/docling-models/", "CDLA-Permissive-2.0"),
    Rule(r"^https://huggingface\.co/minishlab/potion-base-8M/",
         "MIT (potion-base-8M, Minish Lab; distilled from BAAI's bge-base-en-v1.5, MIT)"),
    Rule(r"^https://huggingface\.co/wybxc/DocLayout-YOLO",
         "Apache-2.0 (its model card); derived from DocLayout-YOLO, AGPL-3.0",
         source=("DocLayout-YOLO's source and weights: "
                 "https://github.com/opendatalab/DocLayout-YOLO")),
    Rule(r"^https://huggingface\.co/datasets/awwaawwa/BabelDOC-Assets/.*GoNoto", "Unlicense"),
    Rule(r"^https://huggingface\.co/datasets/awwaawwa/BabelDOC-Assets/.*SourceHan", "OFL-1.1"),
    Rule(r"^https://huggingface\.co/csukuangfj/sherpa-onnx-whisper-base/.*test_wavs/",
         "CC-BY-4.0 (LibriSpeech)"),
    Rule(r"^https://huggingface\.co/csukuangfj/sherpa-onnx-whisper-(base|tiny)/",
         "MIT (Whisper)"),
    Rule(r"^https://download\.blender\.org/release/", "GPL-2.0-or-later",
         source="Blender's source archive (download.blender.org/source/), mirrored beside it"),
    Rule(r"^https://builds\.dotnet\.microsoft\.com/", "MIT"),
    Rule(r"^https://static\.rust-lang\.org/", "MIT OR Apache-2.0"),
    Rule(r"^https://extensions\.duckdb\.org/.*/spatial\.", "MIT (with GEOS, LGPL-2.1)",
         source=("the extension's source and its GEOS: "
                 "https://github.com/duckdb/duckdb-spatial")),
    Rule(r"^https://extensions\.duckdb\.org/", "MIT"),
    Rule(r"^https://github\.com/WyattBlue/auto-editor/releases/",
         ("GPL-2.0-or-later (the build links FFmpeg with x264 and x265; auto-editor itself "
          "is the Unlicense)"),
         source=("auto-editor's source: this mirror's tag for auto-editor; its libraries "
                 "and their sources: ae.nimble in that source")),
    Rule(r"^https://gitlab\.com/api/v4/projects/4207231/packages/generic/graphviz-releases/",
         "EPL-2.0", source="Graphviz's source: this mirror's tag for graphviz"),
    Rule(r"^https://gitlab\.com/graphviz/graphviz/-/archive/", "EPL-2.0",
         source="the archive is Graphviz's source"),
    Rule(r"^https://github\.com/astral-sh/uv/", "MIT OR Apache-2.0"),
    Rule(r"^https://github\.com/astral-sh/python-build-standalone/",
         "PSF-2.0 (CPython) and its bundled libraries' permissive licences"),
    Rule(r"^https://github\.com/tectonic-typesetting/tectonic/", "MIT"),
    Rule(r"^https://ftp\.gnu\.org/gnu/", "GPL-3.0-or-later",
         source="the archive is the program's source"),
    Rule(r"^https://github\.com/westes/flex/", "BSD-2-Clause"),
    Rule(r"^https://github\.com/Kitware/CMake/", "BSD-3-Clause"),
    Rule(r"^https://www\.kernel\.org/pub/software/scm/git/", "GPL-2.0-only",
         source="the archive is git's source"),
)

# Ubuntu source packages the pinned .debs are built from, and their licences (each
# package's debian/copyright). A source package not listed is held.
UBUNTU_SOURCES = {
    "alsa-lib": "LGPL-2.1-or-later", "systemd": "LGPL-2.1-or-later", "wayland": "MIT",
    "libxkbcommon": "MIT", "poppler": "GPL-2.0-or-later", "sqlite3": "blessing (public domain)",
    "tmux": "ISC", "libevent": "BSD-3-Clause", "tesseract": "Apache-2.0",
    "leptonlib": "BSD-2-Clause", "xorg-server": "MIT AND X11", "gts": "LGPL-2.0-or-later",
}
# Launchpad's file URLs name only the binary package: its source package.
LAUNCHPAD_SOURCES = {"libgts-0.7-5t64": "gts"}
_UBUNTU_DEB = re.compile(
    r"^(?P<pool>https://(?:[a-z]+\.)?(?:archive|ports)\.ubuntu\.com/ubuntu(?:-ports)?/pool/"
    r"(?P<comp>[a-z]+)/[^/]+/(?P<src>[^/]+))/(?P<bin>[^_/]+)_(?P<ver>[^_/]+)_[^_/]+\.deb$")
_LAUNCHPAD_DEB = re.compile(
    r"^(?P<files>https://launchpad\.net/ubuntu/\+archive/primary/\+files)/(?P<bin>[^_/]+)_"
    r"(?P<ver>[^_/]+)_[^_/]+\.deb$")

# Pins of upstream code held for the owner's decision: nothing is copied for them.
PIN_HOLDS: dict[str, str] = {}
# Pins of upstream code whose terms do not allow redistribution: nothing is copied, and each
# person's own install fetches it from the original at the pinned commit.
PIN_REFUSALS: dict[str, str] = {
    # Scientific Skills' rowan part (manifest nonfree_parts): its pin is "<entry>/<part>".
    "scientific-skills/rowan": ("Rowan's skill declares a proprietary licence, and Rowan's Terms of Service grant "
              "no right to copy Rowan's documentation: fetched from K-Dense's repository at "
              "the pinned commit by each install, never copied"),
}


# One pinned upstream commit of an entry.
@dataclass
class Pin:
    entry: str
    repo: str
    commit: str
    upstream_tag: str
    licence: str
    licence_files: list[str]
    authors: str
    paths: list[str]
    status: str = "mirror"
    reason: str = ""
    tag: str = ""
    size: int | None = None           # GitHub's repository size, when asked (bytes)
    remote: str = ""                  # what `git ls-remote` said of the pinned tag


# One pinned file: where it is published, what it must be, and the decision on it.
@dataclass
class Item:
    url: str
    sha256: str
    size: int
    kind: str
    entries: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    licence: str = ""
    status: str = ""
    reason: str = ""
    source_at: str = ""
    source_fetch: list[str] = field(default_factory=list)
    probed: int | None = None
    probe_error: str = ""
    # The dry run's answer for each source_fetch URL: [size or None, error or ""].
    source_probed: list = field(default_factory=list)

    @property
    def known_size(self) -> int | None:
        return self.size or self.probed


# The corresponding source of a strong copyleft package an entry's Python lockfile pins from
# PyPI, mirrored beside the pin as every copyleft release file's is (a wheel is a permanent
# registry's, listed and never copied): {(package, version): (its licence, where its source is,
# [(url, sha256, size, what it is)])}. Each archive is byte for byte what upstream publishes,
# checked against its sha256. A lockfile that pins another version of a package named here is
# refused by tests/entries/test_mirror.py until its source is pinned here.
REGISTRY_SOURCES: dict[tuple[str, str], tuple[str, str, list[tuple[str, str, int, str]]]] = {
    ("pymupdf", "1.27.2.2"): (
        "AGPL-3.0 (or Artifex's commercial licence)",
        ("PyMuPDF 1.27.2.2's source distribution, and MuPDF 1.27.2's source (the MuPDF its "
         "setup.py builds it from), both mirrored here"),
        [(("https://files.pythonhosted.org/packages/f1/32/f6b645c51d79a188a4844140c5dabca7b48"
           "7ad56c4be69c4bc782d0d11a9/pymupdf-1.27.2.2.tar.gz"),
          "ea8fdc3ab6671ca98f629d5ec3032d662c8cf1796b146996b7ad306ac7ed3335", 85354380,
          "PyMuPDF 1.27.2.2's source"),
         ("https://mupdf.com/downloads/archive/mupdf-1.27.2-source.tar.gz",
          "553867b135303dc4c25ab67c5f234d8e900a0e36e66e8484d99adc05fe1e8737", 66968384,
          "MuPDF 1.27.2's source")]),
    ("pymupdf", "1.26.7"): (
        "AGPL-3.0 (or Artifex's commercial licence)",
        ("PyMuPDF 1.26.7's source distribution, and MuPDF 1.26.12's source (the MuPDF its "
         "setup.py builds it from), both mirrored here"),
        [(("https://files.pythonhosted.org/packages/48/d6/09b28f027b510838559f7748807192149c4"
           "19b30cb90e6d5f0cf916dc9dc/pymupdf-1.26.7.tar.gz"),
          "71add8bdc8eb1aaa207c69a13400693f06ad9b927bea976f5d5ab9df0bb489c3", 84327033,
          "PyMuPDF 1.26.7's source"),
         ("https://mupdf.com/downloads/archive/mupdf-1.26.12-source.tar.gz",
          "6baf910928f404167ba49be6340195dec340795724722b331f5a2143f5aa0d01", 64536473,
          "MuPDF 1.26.12's source")]),    ("pymupdf", "1.25.2"): (
        "AGPL-3.0 (or Artifex's commercial licence)",
        ("PyMuPDF 1.25.2's source distribution, and MuPDF 1.25.2's source (the MuPDF its "
         "setup.py builds it from), both mirrored here"),
        [(("https://files.pythonhosted.org/packages/40/fc/dd8776dc5c2f8cf0e51cf81a5f1de3840996be"
           "d7ca03ec768b0733024fb9/pymupdf-1.25.2.tar.gz"),
          "9ea88ff1b3ccb359620f106a6fd5ba6877d959d21d78272052c3496ceede6eec", 63814915,
          "PyMuPDF 1.25.2's source"),
         ("https://mupdf.com/downloads/archive/mupdf-1.25.2-source.tar.gz",
          "36ccf6a5e691e188acf8db6e98d08bf05f27bb4ce30432dc15fc76d329a92d4d", 54635699,
          "MuPDF 1.25.2's source")]),
    ("pymupdf", "1.28.2"): (
        "AGPL-3.0 (or Artifex's commercial licence)",
        ("PyMuPDF 1.28.2's source distribution, and MuPDF 1.28.2's source (the MuPDF its "
         "setup.py builds it from), both mirrored here"),
        [(("https://files.pythonhosted.org/packages/a3/fb/b6761fa2d5266f2cdb24c3b91f4023070ab784"
           "8381417678e7a289a1d52a/pymupdf-1.28.2.tar.gz"),
          "5e0be7908a715aa20333caddd73f1d6f01e4cd0c26e869fa2dd0b7f344da2249", 87903557,
          "PyMuPDF 1.28.2's source"),
         ("https://mupdf.com/downloads/archive/mupdf-1.28.2-source.tar.gz",
          "44075a84e329db55b9bef5f342a70fd26d69e48ad1d33cb89d9664581c641156", 68898646,
          "MuPDF 1.28.2's source")]),
    # AI-Scientist-v3's reviewer (src/aireview.py: pymupdf4llm>=0.2,<1): pymupdf4llm 0.x is its
    # own code (pure Python), AGPL-3.0 like PyMuPDF.
    ("pymupdf4llm", "0.3.4"): (
        "AGPL-3.0 (or Artifex's commercial licence)",
        "pymupdf4llm 0.3.4's source distribution, mirrored here",
        [(("https://files.pythonhosted.org/packages/a6/9b/97c4fad642f0147af3e884126d80635a1fae02"
           "c836fde9c22f0efc053254/pymupdf4llm-0.3.4.tar.gz"),
          "48d396a5fb3c14351493c7f1dd25b2a843efdbdc4526e489ee100643a2cebec1", 74956,
          "pymupdf4llm 0.3.4's source")]),
    ("pymupdf", "2.0"): (
        "AGPL-3.0 (or Artifex's commercial licence)",
        ("PyMuPDF 2.0's source distribution, MuPDF 1.28.5's source (the MuPDF its setup.py "
         "builds it from), and its Linux x86-64 wheel, which alone holds the Python source and "
         "models of its layout and 4llm parts (its source distribution does not; the arm64 "
         "wheel's are the same files), all mirrored here"),
        [(("https://files.pythonhosted.org/packages/b0/23/3575cf6652171bba33fd4b41d34ab92c7ee75b"
           "b5e5790f5a2a044b9ba49b/pymupdf-2.0.tar.gz"),
          "7733136f626fffe98677daa53c906eb45f2eb486a6450dbcfd652cbbd760f1e2", 88806289,
          "PyMuPDF 2.0's source"),
         ("https://mupdf.com/downloads/archive/mupdf-1.28.5-source.tar.gz",
          "98a5c10cda20c3992cdf76ff6b2a1149c32bd79cc796d3f703230b1185b7e934", 68919385,
          "MuPDF 1.28.5's source"),
         (("https://files.pythonhosted.org/packages/f6/fc/cbdf76a9b9bdacc50e9ef3099cca4c8bb9a3"
           "69be033abfd0c0097ba4e8ef/pymupdf-2.0-cp311-abi3-manylinux_2_28_x86_64.whl"),
          "f92e8a7ae92c7b1cbffcbe8764166ab1234e0a37b07549f5951e7739241d34f0", 68938796,
          "PyMuPDF 2.0's layout and 4llm source, in its wheel")]),
}


# Packages that are empty at the version the catalog pins, each a wheel of metadata alone (no
# code, no licence file) that only makes pip install the package its code now lives in:
# {(package, version): (the wheel's sha256, the package whose wheel holds its code)}.
# pymupdf4llm 2.0 and pymupdf-layout 2.0: their code is part of PyMuPDF 2.0 (AGPL-3.0), whose
# source REGISTRY_SOURCES mirrors (pymupdf-layout 1.x was its own code, under PolyForm
# Noncommercial or Artifex's commercial licence: it is not pinned anywhere).
EMPTY_PACKAGES: dict[tuple[str, str], tuple[str, str]] = {
    ("pymupdf4llm", "2.0"): ("43d4b4a2d0bf8b9b4d7f21a48875ef0016018dbad6677ef6b01ef2b0f6e392dd",
                             "pymupdf"),
    ("pymupdf-layout", "2.0"): ("03ac486c796839eae5c46e910364ad524fb1e83c7dc34553e8e704939d0236a7",
                                "pymupdf"),
}


# Returns: {package (lower case): version} of a Python lockfile's text (its "name==version"
#   lines).
def lock_pins(text: str) -> dict[str, str]:
    return {m.group(1).lower().replace("_", "-"): m.group(2)
            for m in re.finditer(r"(?m)^([A-Za-z0-9][A-Za-z0-9._\-]*)==([^\s;\\]+)", text)}


# Returns: What kind of release file ``url`` is (for the report and the manifest).
def kind_of(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    host, path = u.netloc, u.path
    if host in REGISTRY_HOSTS:
        return "registry"
    if path.endswith(".deb") and (host.endswith("ubuntu.com") or host == "launchpad.net"):
        return "ubuntu-deb"
    if host == "github.com" and "/releases/download/" in path:
        tag = path.split("/releases/download/", 1)[1].split("/", 1)[0]
        return "dated-build" if _DATED.search(tag + "/") else "github-release"
    if host == "raw.githubusercontent.com" or (host == "github.com" and "/raw/" in path):
        return "git-file"
    if host == "huggingface.co":
        return "huggingface"
    if host in ("ftp.math.utah.edu", "archive.org", "mirrors.ctan.org", "ctan.org") \
            or "/tex/" in path:
        return "archive"
    if "nightly" in path:
        return "dated-build"
    return "vendor-download"


# Decides ``item`` by its licence: the rules, an Ubuntu package's source, or the entry's own
# release (``own``: {repo URL prefix: (entry id, licence, tag name)}). Sets licence, status,
# reason, source_at and source_fetch.
def decide(item: Item, own: dict[str, tuple[str, str, str]]) -> None:
    url = item.url
    for rule in LICENCE_RULES:
        if re.search(rule.pattern, url):
            item.licence, item.status, item.reason = rule.licence, rule.status, rule.reason
            item.source_at = rule.source
            version = re.search(r"download\.blender\.org/release/.*blender-(\d+\.\d+\.\d+)-",
                                url)
            if version:
                item.source_fetch = [("https://download.blender.org/source/blender-"
                                      f"{version.group(1)}.tar.xz")]
            return
    deb = _UBUNTU_DEB.match(url) or _LAUNCHPAD_DEB.match(url)
    if deb:
        _decide_deb(item, deb)
        return
    for prefix, (entry_id, licence, tag) in own.items():
        if url.startswith(prefix + "/releases/download/"):
            item.licence = licence
            if licence.lower() in ("proprietary", "licenseref-proprietary"):
                item.status, item.reason = "refused", f"{entry_id} is proprietary"
            else:
                item.status = "mirror"
                if COPYLEFT.search(licence):
                    item.source_at = f"the pinned source: this mirror's tag {tag}"
            return
    item.licence, item.status = "not determined", "held"
    item.reason = "no licence decided for this file yet: nothing is copied until one is"


def _decide_deb(item: Item, deb: re.Match) -> None:
    parts = deb.groupdict()
    src = parts.get("src") or LAUNCHPAD_SOURCES.get(parts["bin"], "")
    ver = parts["ver"]
    licence = UBUNTU_SOURCES.get(src)
    if parts.get("comp") in ("multiverse", "restricted") or not licence:
        item.licence, item.status = licence or "not determined", "held"
        item.reason = (f"Ubuntu package {parts['bin']} (source {src or 'unknown'}): its "
                       "licence is not decided here")
        return
    item.licence, item.status = licence, "mirror"
    if COPYLEFT.search(licence):
        where = parts.get("pool") or parts.get("files")
        item.source_at = (f"Ubuntu source package {src} {ver}: "
                          f"https://launchpad.net/ubuntu/+source/{src}/{ver}")
        item.source_fetch = [f"{where}/{src}_{ver}.dsc"]


# Returns: (the entries' pins, their pinned files, the registries their lockfiles name), for
#   the entries under ``base`` (the checkout when None), limited to ``only`` when given;
#   with "toolchains" (or no ``only``), the pins of config/toolchains.yaml and
#   config/sandbox_tools.yaml too.
def collect(base: Path | None = None, only: tuple[str, ...] = ()) -> tuple[
        list[Pin], list[Item], list[dict]]:
    root = Path(base) if base is not None else ROOT
    entries = registry.entries(base)
    unknown = [i for i in only if i not in entries and i != "toolchains"]
    if unknown:
        raise ValueError(f"no such entry: {', '.join(unknown)}")
    pins: list[Pin] = []
    items: dict[str, Item] = {}
    registries: list[dict] = []
    own: dict[str, tuple[str, str, str]] = {}
    chosen = [e for i, e in entries.items() if not only or i in only]
    for e in entries.values():
        if e.source_dir is not None:
            own[e.manifest.upstream.repo.rstrip("/")] = (
                e.id, e.manifest.upstream.licence,
                f"{e.id}/{e.manifest.upstream.commit[:12]}")
    for e in chosen:
        m = e.manifest
        if e.source_dir is None:
            pins.append(Pin(entry=e.id, repo=m.upstream.repo, commit="",
                            upstream_tag=m.upstream.tag, licence=m.upstream.licence,
                            licence_files=list(m.upstream.licence_files),
                            authors=m.upstream.authors, paths=[], status="refused",
                            reason=f"{m.name} is proprietary and has no source here: its "
                                   "pinned binary runs as published, never copied"))
        elif m.upstream.kind == "vendor-terms":
            # A vendor's terms page, pinned by its text's sha256: there is no repository to
            # mirror, and the terms are the vendor's to serve.
            pins.append(Pin(entry=e.id, repo=m.upstream.repo, commit="",
                            upstream_tag=m.upstream.tag, licence=m.upstream.licence,
                            licence_files=list(m.upstream.licence_files),
                            authors=m.upstream.authors, paths=[], status="refused",
                            reason=f"{m.name}'s source record is its vendor's terms, which "
                                   "only the vendor serves"))
        else:
            record = upstream.read_record(e.source_dir)
            pin = Pin(entry=e.id, repo=record["repo"], commit=record["commit"],
                      upstream_tag=record.get("tag") or "", licence=record["licence"],
                      licence_files=list(m.upstream.licence_files),
                      authors=m.upstream.authors, paths=list(record.get("paths") or ()),
                      tag=f"{e.id}/{record['commit'][:12]}")
            if e.id in PIN_HOLDS:
                pin.status, pin.reason = "held", PIN_HOLDS[e.id]
            if e.id in PIN_REFUSALS:
                pin.status, pin.reason = "refused", PIN_REFUSALS[e.id]
            pins.append(pin)
            for name, part in m.nonfree_parts.items():
                # Each non-free part's own pinned copy (nonfree_upstream/<id>/<part>), under its
                # own licence: mirrored or refused as its terms allow.
                rec = upstream.read_record(e.part_dir(name))
                pid = f"{e.id}/{name}"
                pp = Pin(entry=pid, repo=rec["repo"], commit=rec["commit"],
                         upstream_tag=rec.get("tag") or "", licence=rec["licence"],
                         licence_files=list(part.licence_files), authors=part.authors,
                         paths=list(rec.get("paths") or ()),
                         tag=f"{pid}/{rec['commit'][:12]}")
                if pid in PIN_REFUSALS:
                    pp.status, pp.reason = "refused", PIN_REFUSALS[pid]
                pins.append(pp)
        i = m.install
        named = [(f"release {p}", d) for p, d in i.release.items()]
        named += [(f"extra {p}", d) for p, ds in i.extra.items() for d in ds]
        named += [(f"data {d.to or Path(d.url).name}", d) for d in i.data]
        for what, d in named:
            _add(items, own, d.url, d.sha256, d.size, e.id, f"{e.id}: {what}")
        registries += _registries(e)
        _add_registry_sources(items, e)
    if not only or "toolchains" in only:
        for name, url, sha256, size in _toolchain_pins(root):
            _add(items, own, url, sha256, size, "toolchains", f"toolchains: {name}")
        pins += _system_pins(root)
    return pins, list(items.values()), registries


# Returns: The pins of system_upstream/ under ``root``: the sources of the open-source
#   projects Haskap itself runs on (not catalog entries), mirrored like an entry's.
def _system_pins(root: Path) -> list[Pin]:
    folder = root / upstream.SYSTEM
    pins: list[Pin] = []
    for src in sorted(folder.iterdir()) if folder.is_dir() else ():
        if not (src / upstream.RECORD).is_file():
            continue
        record = upstream.read_record(src)
        pins.append(Pin(entry=src.name, repo=record["repo"], commit=record["commit"],
                        upstream_tag=record.get("tag") or "", licence=record["licence"],
                        licence_files=[], authors=f"the {src.name} authors",
                        paths=list(record.get("paths") or ()),
                        tag=f"{src.name}/{record['commit'][:12]}"))
    return pins


def _add(items: dict[str, Item], own, url: str, sha256: str, size: int, entry: str,
         name: str) -> None:
    key = sha256 or url
    item = items.get(key)
    if item is None:
        item = items[key] = Item(url=url, sha256=sha256, size=int(size or 0),
                                 kind=kind_of(url))
        decide(item, own)
    if entry not in item.entries:
        item.entries.append(entry)
    item.names.append(name)


# Adds to ``items`` the corresponding source of each package of REGISTRY_SOURCES that entry
# ``e``'s Python lockfile pins at that version: mirrored, with its licence and where it is.
def _add_registry_sources(items: dict[str, Item], e) -> None:
    lockfile = e.manifest.install.lockfile
    if not lockfile or lockfile.endswith(".json"):
        return
    pins = lock_pins((e.adapter_dir / lockfile).read_text(encoding="utf-8"))
    for (package, version), (licence, where, sources) in REGISTRY_SOURCES.items():
        if pins.get(package) != version:
            continue
        for url, sha256, size, what in sources:
            item = items.get(sha256)
            if item is None:
                item = items[sha256] = Item(url=url, sha256=sha256, size=size,
                                            kind="corresponding-source", licence=licence,
                                            status="mirror", source_at=where)
            if e.id not in item.entries:
                item.entries.append(e.id)
            item.names.append(f"{e.id}: {what} (for {package} {version} in {lockfile})")


# Returns: The registries an entry's lockfiles install from, each listed, never mirrored.
def _registries(e) -> list[dict]:
    m = e.manifest.install
    out = []
    if m.lockfile:
        lock = e.adapter_dir / m.lockfile
        if lock.name == "package-lock.json":
            packages = len(json.loads(lock.read_text(encoding="utf-8")).get("packages") or {})
            out.append({"entry": e.id, "registry": "npm", "lockfile": _rel(lock),
                        "packages": max(packages - 1, 0)})
        else:
            text = lock.read_text(encoding="utf-8")
            count = len(re.findall(r"(?m)^[A-Za-z0-9][A-Za-z0-9._\-\[\],]*==", text))
            out.append({"entry": e.id, "registry": "PyPI", "lockfile": _rel(lock),
                        "packages": count})
    if m.node_lockfile and e.source_dir is not None:
        lock = e.source_dir / m.node_lockfile
        try:
            packages = len(json.loads(lock.read_text(encoding="utf-8")).get("packages") or {})
        except (OSError, ValueError):
            packages = 0
        out.append({"entry": e.id, "registry": "npm", "lockfile": _rel(lock),
                    "packages": max(packages - 1, 0)})
    for row in out:
        row["status"] = "permanent registry, not mirrored"
    return out


def _rel(p: Path) -> str:
    try:
        return Path(p).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(p)


# Yields: (name, url, sha256, size) for each pinned download of config/toolchains.yaml
#   (every platform's block) and config/sandbox_tools.yaml under ``root``, the voice model's
#   files, and Google Chrome (no pin: recorded as refused).
def _toolchain_pins(root: Path):
    import yaml

    for config in ("toolchains.yaml", "sandbox_tools.yaml"):
        path = root / "config" / config
        if not path.is_file():
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for key, decl in doc.items():
            if not isinstance(decl, dict):
                continue
            yield from _walk(key, decl)
            if key == "voice":
                # Its model, and the lightest one, which setup installs on a fresh computer.
                from harness.voice import runtime as voice_runtime

                model = decl.get("model") or {}
                light = voice_runtime.with_default(decl, voice_runtime.lightest(decl))["model"]
                files = [(model, f) for f in [*(model.get("files") or {}).values(),
                                              decl.get("check") or {}]]
                if light.get("id") != model.get("id"):
                    files += [(light, f) for f in (light.get("files") or {}).values()]
                for m, f in files:
                    if f.get("path") and m.get("source") and m.get("revision"):
                        yield (f"voice {f['path']}",
                               f"{m['source']}/resolve/{m['revision']}/{f['path']}",
                               f.get("sha256", ""), int(f.get("size") or 0))
            if key == "browser":
                yield "browser (Google Chrome)", "https://dl.google.com/linux/chrome/deb", "", 0


def _walk(name: str, decl: dict):
    if isinstance(decl.get("url"), str) and decl["url"].startswith("https://"):
        yield name, decl["url"], str(decl.get("sha256") or ""), int(decl.get("size") or 0)
    for k, v in decl.items():
        if isinstance(v, dict):
            yield from _walk(f"{name} {k}", v)


# ------------------------------------------------------------------ probing (dry run)

# A host that answers but gives no size (an archive made on request).
class NoSize(ValueError):
    pass


# Returns: The size in bytes ``url`` would download (asked with HEAD, following redirects,
#   else a one-byte range request).
# Errors: OSError when it cannot be reached (urllib.error.HTTPError for a 404); NoSize when it
#   answers without a size.
def probe_size(url: str) -> int:
    for method, headers in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        req = urllib.request.Request(url, method=method,
                                     headers={"User-Agent": USER_AGENT, **headers})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = resp.headers.get("Content-Range", "").rpartition("/")[2]
                length = resp.headers.get("X-Linked-Size") or resp.headers.get(
                    "Content-Length")
                if method == "GET" and total.isdigit():
                    return int(total)
                if method == "HEAD" and length and length.isdigit() and int(length) > 0:
                    return int(length)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                raise
            if method == "GET":
                raise
    raise NoSize("the host gives no size")


# Returns: GitHub's size of repository ``repo`` in bytes (its whole history), or None.
def github_size(repo: str) -> int | None:
    m = re.match(r"^https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", repo)
    if not m:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}",
                                 headers={"User-Agent": USER_AGENT,
                                          "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return int(json.load(resp).get("size") or 0) * 1024
    except (OSError, ValueError):
        return None


# Returns: What the original says of the pin now: "tag ok", "tag moved to <id>", "tag
#   missing", "no tag pinned", "unreachable: ...".
def remote_state(pin: Pin) -> str:
    if not pin.upstream_tag:
        return "no tag pinned"
    ref = f"refs/tags/{pin.upstream_tag}"
    try:
        out = _git_out(None, "ls-remote", pin.repo, ref, ref + "^{}", timeout=120)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        return "unreachable: " + (getattr(exc, "stderr", "") or str(exc)).strip()[-200:]
    ids = {line.split()[1]: line.split()[0] for line in out.splitlines() if line.strip()}
    got = ids.get(ref + "^{}") or ids.get(ref)
    if got is None:
        return "tag missing"
    return "tag ok" if got == pin.commit else f"tag moved to {got[:12]}"


# Fills each pin's size and remote state and each item's probed size, concurrently;
# ``cache`` (a JSON file, when given) keeps answers between runs.
def probe(pins: list[Pin], items: list[Item], cache: Path | None = None) -> None:
    known: dict = {}
    if cache and cache.is_file():
        known = json.loads(cache.read_text(encoding="utf-8"))

    def ask(url: str) -> list:
        key = "size " + url
        if key not in known:
            try:
                known[key] = [probe_size(url), ""]
            except NoSize as exc:
                known[key] = [None, f"nosize: {exc}"]
            except (OSError, ValueError) as exc:
                known[key] = [None, str(exc)[:200]]
        return known[key]

    def size_of(item: Item):
        if item.status == "mirror" and not item.size:
            item.probed, item.probe_error = ask(item.url)
        item.source_probed = [ask(u) for u in item.source_fetch]

    def pin_of(pin: Pin):
        k1, k2 = "repo " + pin.repo, f"remote {pin.repo} {pin.upstream_tag} {pin.commit}"
        if k1 not in known:
            known[k1] = github_size(pin.repo)
        if k2 not in known:
            known[k2] = remote_state(pin)
        pin.size, pin.remote = known[k1], known[k2]

    wanted = [i for i in items if i.status == "mirror" and (not i.size or i.source_fetch)]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        list(pool.map(size_of, wanted))
        list(pool.map(pin_of, [p for p in pins if p.commit]))
    if cache:
        cache.write_text(json.dumps(known, indent=1), encoding="utf-8")


# ------------------------------------------------------------------ the report

def _mb(n: int | None) -> str:
    return "?" if n is None else f"{n / 1e6:,.1f} MB"


# Returns: The dry run's summary as lines for the person.
def report(pins: list[Pin], items: list[Item], registries: list[dict]) -> list[str]:
    out = []
    mirrored = [p for p in pins if p.status == "mirror"]
    git_known = sum(p.size or 0 for p in mirrored)
    git_unknown = [p.entry for p in mirrored if p.size is None]
    files = [i for i in items if i.status == "mirror"]
    files_known = sum(i.known_size or 0 for i in files)
    files_unknown = [i for i in files if i.known_size is None]
    out.append(f"Upstream code: {len(mirrored)} pins to mirror ({len({p.repo for p in mirrored})}"
               f" repositories), about {_mb(git_known)} of history (GitHub's repository sizes"
               + (f"; unknown for {', '.join(git_unknown)}" if git_unknown else "") + ")")
    out.append(f"Release files: {len(files)} to mirror, {_mb(files_known)}"
               + (f" (+{len(files_unknown)} of unknown size)" if files_unknown else ""))
    sources = [(u, r) for i in files for u, r in zip(i.source_fetch, i.source_probed,
                                                    strict=False)]
    if sources:
        out.append(f"Corresponding sources fetched beside copyleft files: {len(sources)} "
                   f"({_mb(sum(r[0] or 0 for _u, r in sources))} asked; a .dsc's listed "
                   "files are counted when fetched)")
    out.append(f"Total to mirror: about {_mb(git_known + files_known)}")
    out.append("")
    out.append("Items by kind and decision:")
    table: dict[tuple[str, str], list[int]] = {}
    for i in items:
        row = table.setdefault((i.kind, i.status), [0, 0])
        row[0] += 1
        row[1] += i.known_size or 0
    for (kind, status), (n, size) in sorted(table.items()):
        out.append(f"  {kind:16} {status:9} {n:4}  {_mb(size)}")
    out.append(f"  {'git':16} {'mirror':9} {len(mirrored):4}")
    for status in ("held", "refused"):
        n = sum(1 for p in pins if p.status == status)
        if n:
            out.append(f"  {'git':16} {status:9} {n:4}")
    lock_rows = {}
    for r in registries:
        lock_rows.setdefault(r["registry"], [0, 0])
        lock_rows[r["registry"]][0] += 1
        lock_rows[r["registry"]][1] += r["packages"]
    for reg, (n, packages) in sorted(lock_rows.items()):
        out.append(f"  lockfiles ({reg}): {n} lockfiles, {packages} packages: permanent "
                   "registry, not mirrored")
    out.append("")
    out.append("Not redistributable (nothing copied):")
    for p in pins:
        if p.status == "refused":
            out.append(f"  - {p.entry} (code): {p.reason}")
    for i in items:
        if i.status == "refused":
            out.append(f"  - {', '.join(i.names[:3])}{' ...' if len(i.names) > 3 else ''}: "
                       f"{i.licence}. {i.reason}")
    out.append("Held for the owner's decision (nothing copied):")
    held = [p for p in pins if p.status == "held"] + [i for i in items if i.status == "held"]
    for h in held:
        label = f"{h.entry} (code)" if isinstance(h, Pin) else ", ".join(h.names[:3])
        out.append(f"  - {label}: {h.reason}")
    if not held:
        out.append("  (none)")
    out.append("")
    out.append("At risk, noticed:")
    for line in risks(pins, items):
        out.append("  - " + line)
    return out


# Returns: What looks likely to disappear or not fit, as lines.
def risks(pins: list[Pin], items: list[Item]) -> list[str]:
    out = []
    for i in items:
        if i.status == "mirror" and i.probe_error.startswith("nosize"):
            out.append(f"its host gives no size before it is downloaded: {i.url}")
        elif i.status == "mirror" and i.probe_error:
            out.append(f"could not be reached now ({i.probe_error}): {i.url}")
        for url, (_size, error) in zip(i.source_fetch, i.source_probed, strict=False):
            if error and not error.startswith("nosize"):
                out.append(f"its corresponding source could not be reached now ({error}): "
                           f"{url}")
    for p in pins:
        if p.remote == "tag missing":
            out.append(f"{p.entry}: upstream has no tag {p.upstream_tag!r} (Haskap's label for "
                       f"{p.commit[:12]}), so the commit survives upstream only while a "
                       "branch keeps it")
        elif p.remote and p.remote not in ("tag ok", "no tag pinned"):
            out.append(f"{p.entry}: upstream tag {p.upstream_tag!r} {p.remote} "
                       f"(pinned {p.commit[:12]})")
    untagged = [p.entry for p in pins if p.commit and p.remote == "no tag pinned"]
    if untagged:
        out.append(f"{len(untagged)} pins name no upstream tag, so the commit survives "
                   f"upstream only while a branch keeps it: {', '.join(untagged)}")
    dated = [i for i in items if i.kind == "dated-build" and i.status == "mirror"]
    for i in dated:
        out.append(f"dated build (a project that publishes dated builds prunes old ones): "
                   f"{i.url}")
    debs = [i for i in items if i.kind == "ubuntu-deb" and "ubuntu.com/" in i.url]
    if debs:
        out.append(f"{len(debs)} Ubuntu .debs are fetched from the archive's pool, which drops "
                   "a version once an update replaces it (it then lives only on Launchpad)")
    big = [i for i in items if (i.known_size or 0) > ASSET_LIMIT]
    for i in big:
        out.append(f"larger than a GitHub release asset may be (2 GiB): {i.url}")
    files = [i for i in items if i.status == "mirror"]
    if len(files) > ASSETS_PER_RELEASE:
        out.append(f"{len(files)} files: more than one GitHub release holds "
                   f"({ASSETS_PER_RELEASE}); publish them across releases")
    unpinned = [i for i in files if not i.size]
    if unpinned:
        out.append(f"{len(unpinned)} mirrored files pin no size (their sha256 is pinned)")
    hosts = {urllib.parse.urlsplit(p.repo).netloc for p in pins if p.commit}
    for h in sorted(hosts - {"github.com"}):
        out.append(f"upstream code hosted outside GitHub ({h}): its size was not asked")
    return out


# ------------------------------------------------------------------ building

def _git_out(repo: Path | None, *a: str, timeout: float = 3600) -> str:
    from harness.runtime.run_env import subprocess_env

    cmd = ["git", *(["-C", str(repo)] if repo else []), *a]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout,
                          env={**subprocess_env(harness_tools=False),
                               "GIT_TERMINAL_PROMPT": "0"}).stdout.strip()


# Returns: ``url`` at ``index_url`` (a stand-in: the same path there), or ``url``.
def _at(url: str, index_url: str) -> str:
    if not index_url:
        return url
    return index_url.rstrip("/") + "/" + urllib.parse.urlsplit(url).path.lstrip("/")


# Downloads ``url`` to ``dest`` streaming, checking ``sha256`` and ``size`` when given.
# Returns: (its sha256, its size).
# Errors: ValueError when it is not the pinned file; OSError when it cannot be fetched.
def download(url: str, dest: Path, *, sha256: str = "", size: int = 0) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=600) as resp, dest.open("wb") as out:
        for chunk in iter(lambda: resp.read(1 << 20), b""):
            n += len(chunk)
            if size and n > size:
                raise ValueError(f"{url} is larger than its pinned {size} bytes")
            h.update(chunk)
            out.write(chunk)
    if size and n != size:
        raise ValueError(f"{url} is {n} bytes, not the pinned {size}")
    if sha256 and h.hexdigest() != sha256:
        raise ValueError(f"{url} has sha256 {h.hexdigest()}, not the pinned {sha256}")
    return h.hexdigest(), n


# Puts the file at ``url`` into ``files`` under its sha256 (checked against ``sha256`` when
# pinned); a file already there with that sha256 is kept.
# Returns: (sha256, size).
def store(url: str, files: Path, *, sha256: str = "", size: int = 0) -> tuple[str, int]:
    if sha256 and (files / sha256).is_file():
        kept = files / sha256
        h = hashlib.sha256()
        with kept.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() == sha256:
            return sha256, kept.stat().st_size
    with tempfile.NamedTemporaryFile(dir=files, prefix=".part-", delete=False) as tmp:
        part = Path(tmp.name)
    try:
        got, n = download(url, part, sha256=sha256, size=size)
        part.chmod(0o644)
        part.replace(files / got)
    finally:
        part.unlink(missing_ok=True)
    return got, n


# Mirrors ``item``'s corresponding source (source_fetch) into ``files``: a Debian source
# package's .dsc and each file it lists (checked against the .dsc's sha256), or a plain
# archive. Returns: The files mirrored, as manifest rows; a row with "error" for one that
# could not be.
def store_source(item: Item, files: Path, index_url: str) -> list[dict]:
    rows = []
    for url in item.source_fetch:
        try:
            sha, n = store(_at(url, index_url), files)
            rows.append({"url": url, "sha256": sha, "size": n, "file": f"files/{sha}"})
            if url.endswith(".dsc"):
                for name, want, want_size in _dsc_files((files / sha).read_text(
                        encoding="utf-8", errors="replace")):
                    part = urllib.parse.urljoin(url, name)
                    s2, n2 = store(_at(part, index_url), files, sha256=want, size=want_size)
                    rows.append({"url": part, "sha256": s2, "size": n2,
                                 "file": f"files/{s2}"})
        except (OSError, ValueError) as exc:
            rows.append({"url": url, "error": str(exc)[:300]})
    return rows


# Returns: (name, sha256, size) for each file a .dsc's Checksums-Sha256 section lists.
def _dsc_files(text: str) -> list[tuple[str, str, int]]:
    rows, inside = [], False
    for line in text.splitlines():
        if line.startswith("Checksums-Sha256:"):
            inside = True
            continue
        if inside:
            if not line.startswith(" "):
                break
            parts = line.split()
            if len(parts) == 3 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
                rows.append((parts[2], parts[0], int(parts[1])))
    return [r for r in rows if "/" not in r[0] and r[0] not in ("", ".", "..")]


# Returns: The annotated tag's message for ``pin``: what it is, whose it is, what is not
#   here and why.
def tag_message(pin: Pin, authors: str, commit_line: str, licence_found: list[str],
                withheld: list[Item], mirrored: int) -> str:
    lines = [
        f"{pin.entry}: an unmodified mirror of {pin.repo} at {pin.commit}",
        "",
        f"This tag points at commit {pin.commit} exactly as {pin.repo}",
        "published it, with its original history, authors and licence files untouched.",
        "It is kept only so that the version Haskap pins stays installable if the original",
        "repository disappears or is rewritten. Haskap claims no authorship of this code;",
        "it belongs to its authors, under its own licence.",
        "",
        f"Original repository: {pin.repo}",
        f"Pinned commit:       {pin.commit}",
        f"Upstream tag:        {pin.upstream_tag or '(none)'}",
        f"Licence:             {pin.licence}"
        + (f" ({', '.join(licence_found)} in the commit)" if licence_found else ""),
        f"Authors:             {authors}",
        f"Commit:              {commit_line}",
    ]
    if pin.paths:
        lines.append(f"Haskap uses:         {len(pin.paths)} paths of it (the whole commit is "
                     "here)")
    lines.append(f"Release files kept for this pin: {mirrored} (by sha256; see manifest.json)")
    if withheld:
        lines += ["", "Not redistributed here, recorded only:"]
        for i in withheld:
            lines.append(f"  - {Path(urllib.parse.urlsplit(i.url).path).name or i.url} "
                         f"({i.licence}): {i.reason}")
    return "\n".join(lines) + "\n"


# Returns: The authors to name for ``pin``: the manifest's, else the copyright lines of its
#   licence files at the commit, else its history's contributors.
def _authors(bare: Path, pin: Pin) -> tuple[str, list[str]]:
    found, lines = [], []
    for name in pin.licence_files:
        try:
            text = _git_out(bare, "show", f"{pin.commit}:{name}", timeout=60)
        except subprocess.CalledProcessError:
            continue
        found.append(name)
        lines += [ln.strip() for ln in text.splitlines()
                  if re.match(r"^\s*(copyright|\(c\)|©)", ln, re.IGNORECASE)][:3]
    authors = pin.authors or "; ".join(dict.fromkeys(lines)) \
        or "the contributors recorded in its history"
    return authors, found


# Fetches ``pin``'s commit with its history from the original into ``bare`` and tags it.
# Returns: The pin's manifest row.
def mirror_pin(bare: Path, pin: Pin, items: list[Item], tagger: str) -> dict:
    row = asdict(pin)
    if pin.status != "mirror":
        return row
    try:
        _git_out(bare, "fetch", "--quiet", "--no-tags", pin.repo, pin.commit)
        if _git_out(bare, "cat-file", "-t", pin.commit) != "commit":
            raise ValueError(f"{pin.commit} is not a commit")
        authors, found = _authors(bare, pin)
        commit_line = _git_out(bare, "show", "-s", "--format=%H, authored by %an on %aI",
                               pin.commit, timeout=60)
        mine = [i for i in items if pin.entry in i.entries]
        withheld = [i for i in mine if i.status in ("refused", "held")]
        message = tag_message(pin, authors, commit_line, found, withheld,
                              sum(1 for i in mine if i.status == "mirror"))
        name, email = re.match(r"^(.*?)\s*<(.*)>$", tagger).groups()
        try:
            existing = _git_out(bare, "rev-parse", f"refs/tags/{pin.tag}^{{commit}}",
                                timeout=60)
        except subprocess.CalledProcessError:
            existing = ""
        if existing and existing != pin.commit:
            raise ValueError(f"tag {pin.tag} already names {existing[:12]}")
        if not existing:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, suffix=".txt") as f:
                f.write(message)
            try:
                _git_out(bare, "-c", f"user.name={name}", "-c", f"user.email={email}", "tag",
                         "-a", "-F", f.name, pin.tag, pin.commit, timeout=60)
            finally:
                os.unlink(f.name)
        if _git_out(bare, "rev-parse", f"refs/tags/{pin.tag}^{{commit}}") != pin.commit:
            raise ValueError(f"tag {pin.tag} does not name {pin.commit}")
        row.update(authors=authors, licence_files_found=found, commit_line=commit_line)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        row.update(status="failed", reason=str(detail).strip()[-400:])
    return row


# Builds the mirror of ``pins`` and ``items`` into ``out`` (see the header).
# Returns: The manifest written.
def build(pins: list[Pin], items: list[Item], registries: list[dict], out: Path, *,
          index_url: str = "", tagger: str = TAGGER, log=print) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    files = out / mirror.FILES
    files.mkdir(exist_ok=True)
    bare = out / mirror.GIT
    if not (bare / "HEAD").is_file():
        _git_out(None, "init", "--quiet", "--bare", str(bare))
    # So a copy served as files, or from this folder, can be fetched by commit id.
    for k, v in (("uploadpack.allowReachableSHA1InWant", "true"),
                 ("uploadpack.allowFilter", "true"), ("gc.auto", "0")):
        _git_out(bare, "config", k, v)
    pin_rows = []
    for pin in pins:
        log(f"code  {pin.entry}: {pin.status}")
        pin_rows.append(mirror_pin(bare, pin, items, tagger))
    _git_out(bare, "update-server-info")
    item_rows = []
    for item in items:
        row = {k: v for k, v in asdict(item).items()
               if k not in ("probed", "probe_error", "source_fetch")}
        if item.status == "mirror" and item.sha256:
            try:
                sha, n = store(_at(item.url, index_url), files, sha256=item.sha256,
                               size=item.size)
                row.update(size=n, file=f"{mirror.FILES}/{sha}")
                log(f"file  {item.url}: {n} bytes")
            except (OSError, ValueError) as exc:
                row.update(status="failed", reason=str(exc)[:300])
                log(f"file  {item.url}: FAILED {exc}")
            if item.source_fetch:
                row["corresponding_source"] = store_source(item, files, index_url)
        elif item.status == "mirror":
            row.update(status="held", reason="no sha256 is pinned, so it cannot be checked")
        item_rows.append(row)
    sums = sorted(p.name for p in files.iterdir() if re.fullmatch(r"[0-9a-f]{64}", p.name))
    (files / "SHA256SUMS").write_text("".join(f"{s}  {s}\n" for s in sums), encoding="utf-8")
    manifest = {
        "format": 1,
        "built": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "haskap_commit": _haskap_commit(),
        "about": ("An unmodified mirror of what Haskap's catalog pins, kept so that each "
                  "pinned version stays installable if its original disappears. Every commit "
                  "is upstream's own, with its history, authors and licence; every file is "
                  "byte for byte the original, named by its sha256. Haskap claims no "
                  "authorship of any of it."),
        "layout": {"git": mirror.GIT, "files": f"{mirror.FILES}/<sha256>"},
        "pins": pin_rows,
        "items": item_rows,
        "registries": registries,
        "licences": licence_table(pin_rows, item_rows),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


# Returns: One row per item and pin: what it is, its licence, whether it may be
#   redistributed, why, and where its corresponding source is.
def licence_table(pin_rows: list[dict], item_rows: list[dict]) -> list[dict]:
    table = []
    for p in pin_rows:
        table.append({"item": f"{p['entry']} code ({p['repo']})", "licence": p["licence"],
                      "redistributable": p["status"] in ("mirror", "failed"),
                      "decision": p["status"], "why": p["reason"] or "its licence allows it",
                      "source": "is the source"})
    for i in item_rows:
        table.append({"item": i["url"], "licence": i["licence"],
                      "redistributable": i["status"] in ("mirror", "failed"),
                      "decision": i["status"],
                      "why": i["reason"] or "its licence allows it",
                      "source": i["source_at"]})
    return table


def _haskap_commit() -> str:
    try:
        return _git_out(ROOT, "rev-parse", "HEAD", timeout=30)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return ""


# Returns: ``out`` resolved. Errors: ValueError when it is inside the repository.
def checked_out_dir(out: Path, base: Path | None = None) -> Path:
    out = Path(out).expanduser().resolve()
    for repo in {ROOT.resolve(), *( [Path(base).resolve()] if base else [])}:
        if out == repo or repo in out.parents:
            raise ValueError(f"--out {out} is inside the repository {repo}: the mirror is "
                             "kept outside it")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Plan or build Haskap's local mirror of pinned "
                                             "upstream code and at-risk release files.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True,
                      help="plan and report sizes without downloading (the default)")
    mode.add_argument("--build", action="store_true", help="write the mirror into --out")
    ap.add_argument("--only", nargs="+", default=[], metavar="ID",
                    help="these entries only ('toolchains' for config/toolchains.yaml's pins)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT,
                    help=f"where the mirror is built, outside the repository ({DEFAULT_OUT})")
    ap.add_argument("--no-probe", action="store_true",
                    help="dry run: ask no host anything (sizes from the pins only)")
    ap.add_argument("--plan", type=Path, help="dry run: also write the plan as JSON here")
    ap.add_argument("--probe-cache", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--checkout", type=Path, help=argparse.SUPPRESS)    # tests' stand-in
    ap.add_argument("--index-url", default="", help=argparse.SUPPRESS)  # tests' stand-in
    ap.add_argument("--tagger", default=TAGGER,
                    help=f"the tags' tagger identity ({TAGGER})")
    args = ap.parse_args(argv)
    if not re.match(r"^.+<[^<>@\s]+@[^<>\s]+>$", args.tagger):
        ap.error("--tagger must be 'Name <email>'")
    try:
        pins, items, registries = collect(args.checkout, tuple(args.only))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not args.build:
        if not args.no_probe:
            probe(pins, items, args.probe_cache)
        print("\n".join(report(pins, items, registries)))
        if args.plan:
            args.plan.write_text(json.dumps({
                "pins": [asdict(p) for p in pins], "items": [asdict(i) for i in items],
                "registries": registries}, indent=1) + "\n", encoding="utf-8")
        print("\nDry run: nothing was downloaded or written. --build writes the mirror into "
              f"--out ({DEFAULT_OUT} by default); nothing is ever pushed.")
        return 0
    try:
        out = checked_out_dir(args.out, args.checkout)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    planned = sum(i.size for i in items if i.status == "mirror")
    parent = out if out.exists() else out.parent
    free = shutil.disk_usage(parent).free
    if planned * 1.2 + (2 << 30) > free:
        print(f"refused: {free >> 30} GB free under {parent}, the pinned files alone need "
              f"{planned >> 30} GB and the code more", file=sys.stderr)
        return 1
    manifest = build(pins, items, registries, out, index_url=args.index_url,
                     tagger=args.tagger)
    failed = [r for r in manifest["pins"] + manifest["items"] if r["status"] == "failed"]
    print(f"mirror written to {out}: {sum(1 for r in manifest['pins'] if r['status'] == 'mirror')}"
          f" tags, {sum(1 for r in manifest['items'] if r.get('file'))} files"
          + (f"; {len(failed)} failed (see manifest.json)" if failed else "")
          + ". Nothing was pushed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
