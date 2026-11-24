# harness/entries/manifest.py
# Purpose: The manifest every catalog entry's adapter ships (adapters/<id>_adapter/
#   manifest.yaml) and its checks: what the upstream project is and where its pinned
#   source lives, how it is installed, what it takes and produces, how its model traffic
#   reaches each kind of connection, and how the adapter delivers each of Haskap's
#   controls.
# Used by: harness.entries.registry (loads every listed manifest), harness.entries.support,
#   harness.entries.install, tests/entries.
#
# The controls are the same for every entry (CONTROLS): a manifest that does not say how
# it delivers one of them is refused, so no entry can be listed with a control missing.
# Adapters differ only in the mechanism (DELIVERY), never in what is delivered.
#
# Model calls an entry's own tools make beside its model client (a skill's script that calls
# OpenRouter for Perplexity or an image model, a library with its own vendor client), declared
# so they reach the provider only through Haskap's proxy, on the run's grant, metered under the
# run's spending cap and recorded; never with a vendor key in the jail:
# * ``tool_routes`` (ToolRoute: {provider, base_url_env, key_env}): for a tool that honours a
#   base-URL variable. Haskap sets ``base_url_env`` to the run's proxy address for that
#   provider and ``key_env`` to a grant token of the run on that provider (minted for the run,
#   on the same admitted call, so the same budget and bounds), as ``models.env`` does for the
#   entry's own client. ``provider`` is a key connection the proxy serves (TOOL_PROVIDERS).
# * ``intercept`` (hosts, each one of MODEL_HOSTS that INTERCEPT_HOSTS maps to a connection):
#   for a tool that hard-codes the vendor's address. In the jail those names resolve to the
#   in-jail forwarder (the jail's network made transparent, harness.runtime.netjail), which
#   presents a certificate from a per-run Haskap certificate authority, trusted only inside
#   that jail (SSL_CERT_FILE, REQUESTS_CA_BUNDLE, CURL_CA_BUNDLE, NODE_EXTRA_CA_CERTS,
#   GRPC_DEFAULT_SSL_ROOTS_FILE_PATH) and never installed on the computer; it ends TLS and
#   hands the request to the proxy with the run's grant token for that provider in place of
#   whatever key the tool sent; the proxy adds the vendor's key. The authority's private key
#   lives only in Haskap's supervisor while the run starts and is dropped once the hosts'
#   certificates are signed (harness.entries.intercept). A request the proxy cannot attribute
#   to a grant of the run is refused.
# An own-client entry declares them under ``models``; a skill pack, which has no ``models`` of
# its own (its host's are its), under ``pack``, and they apply to its host's jail.

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from harness.entries.entry_graph import Graph
from harness.entries.injection import Injection
from harness.entries.signals import Signals

SCHEMA = 1

# Every control each entry must deliver, and the mechanisms an adapter may deliver it by.
DELIVERY: dict[str, frozenset[str]] = {
    # Hold the entry's model requests at the proxy and stop its process group.
    "pause": frozenset({"proxy-hold-and-stop"}),
    # After a stop: start again from a clean copy of the workspace, or continue the
    # entry's own session.
    "resume": frozenset({"restart", "session"}),
    # Web search: blocked entirely (no search hosts, provider-hosted search refused), or
    # every search recorded in the run's Activity with its query and results, with no
    # search limit (Haskap's search service, and the provider's own web_search where the
    # manifest allows it: harness.entries.search_service). It was "search_cap" (blocked or
    # run-limit) until web search lost its search limit (the owner's decision, 2026-11-20).
    "search": frozenset({"blocked", "recorded"}),
    # A command's check before it runs: the entry's own pre-tool hooks, a shell or
    # environment class the entry is configured to use, or kernel-level execve audit;
    # "no-commands" for an entry that runs none.
    "risky_commands": frozenset({"hooks", "environment-shim", "execve-audit",
                                 "no-commands"}),
    # Results are checked by their output kind (harness.entries.kinds), the same
    # for every entry.
    "result_checks": frozenset({"by-output-kind"}),
    # The approval mode (chosen by the composer's send button) decides; real-world actions always ask.
    "approval": frozenset({"settings-mode"}),
    # Repository link, licence and pinned version on the run graph.
    "credit": frozenset({"graph-node"}),
}
CONTROLS: tuple[str, ...] = tuple(DELIVERY)

# The kinds of connection an entry's model traffic must work on, and how it does: a
# provider's API key, OpenRouter, a local model, and each plan Haskap signs in to (Claude
# through Claude Code, ChatGPT through Codex, Kimi Code through its CLI, the GLM Coding
# Plan through Claude Code, GitHub Copilot through the GitHub Copilot CLI).
CONNECTIONS = ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub",
               "glm_sub", "copilot_sub")
Route = Literal["proxy", "native", "rehost", "unsupported"]

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Upstream(_Strict):
    repo: str
    commit: str
    tag: str = ""
    licence: str
    licence_files: tuple[str, ...] = ("LICENSE",)
    authors: str = ""
    # "git" (a repository at a commit) or "vendor-terms": a vendor with no licensed repository
    # (a program published only as downloads), whose source record pins its terms instead
    # (harness.entries.upstream: repo is the terms' URL, no commit, tag the terms' date).
    kind: Literal["git", "vendor-terms"] = "git"

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("upstream.repo must be an https URL")
        return v

    @field_validator("commit")
    @classmethod
    def _commit(cls, v: str) -> str:
        # "" only for a proprietary binary pinned by its hash (EntryManifest._coherent).
        if v and not _COMMIT.match(v):
            raise ValueError("upstream.commit must be a full 40-character commit id")
        return v


class Source(_Strict):
    path: str

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        # catalog_upstream/ for a free licence, nonfree_upstream/ for one that is not
        # (harness.entries.areas; EntryManifest._coherent checks which).
        p = Path(v)
        if p.is_absolute() or ".." in p.parts or not v.startswith(("catalog_upstream/",
                                                                   "nonfree_upstream/")):
            raise ValueError("source.path must be catalog_upstream/<name> (or "
                             "nonfree_upstream/<name> for a non-free licence) inside the "
                             "checkout")
        return v


# The computers a release is pinned for: operating system and processor
# (harness.entries.install.platform_key).
PLATFORMS = ("linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64",
             "windows-arm64")
# Windows is never assumed: an entry runs there only when it says so (a release pinned for
# Windows, its install.extra or compute.platforms naming it), as its tools, wheels and packages
# must exist for Windows and its adapter must have been run there.
WINDOWS_PLATFORMS = ("windows-x64", "windows-arm64")
# The computers an entry installed the same way everywhere runs on when it names none.
DEFAULT_PLATFORMS = tuple(p for p in PLATFORMS if p not in WINDOWS_PLATFORMS)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
# What install.build_env may never set (with any LD_, NPM_, NODE_ or DYLD_ name): where the
# build's programs, packages and settings come from, and Haskap's own offline switches.
_BUILD_ENV_REFUSED = frozenset({"PATH", "HOME", "TMPDIR", "SHELL", "ENV", "BASH_ENV", "CI",
                                "DO_NOT_TRACK", "LANG", "PYTHONPATH", "XDG_CONFIG_HOME",
                                "XDG_CACHE_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR",
                                "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"})


# Returns: ``v`` when it is a relative path that stays inside the folder it is relative
#   to (no "..", not absolute, nothing of Haskap's own marker files).
def _inside(v: str, what: str) -> str:
    p = Path(v)
    if not v or p.is_absolute() or ".." in p.parts or p.parts[0].startswith(".haskap"):
        raise ValueError(f"{what} must be a relative path inside the installation: {v!r}")
    return v


# One pinned download of a release install: where the project publishes it, its sha256
# (checked against the project's own published checksums or signature when it was pinned),
# how it is unpacked and where it lands in the installation. Nothing downloaded is ever run
# while installing.
class Download(_Strict):
    url: str
    sha256: str
    # "tar.gz", "tar.xz" and "zip": an archive unpacked into folder ``to`` ("" is the
    #   installation itself); "deb": a Debian package, its data archive unpacked the same
    #   way (its control files and scripts are never read or run); "file": kept as it is,
    #   at path ``to``; "gz": one gzip-compressed file, kept decompressed at path ``to`` (a
    #   project that publishes each file compressed, such as DuckDB's extensions).
    #   "pkg": a macOS installer package, each Payload's files unpacked the same way
    #   (harness.entries.pkg_unpack; its scripts are never read or run), for a vendor that
    #   publishes a cross-platform part only as one (Unity's Android build support).
    unpack: Literal["tar.gz", "tar.xz", "zip", "deb", "file", "gz", "pkg"]
    to: str = ""
    # An archive's leading folders left out when it is unpacked (its one top folder named
    #   by version and platform), so the program has the same path on every platform.
    strip: int = Field(default=0, ge=0, le=3)
    # Only these members of an archive are unpacked (paths as the archive names them,
    #   before ``strip``), for a download of which an entry uses a small part (one
    #   platform's export templates of an engine's all-platform bundle); () unpacks all.
    only: tuple[str, ...] = ()
    # A zip whose one member is the archive meant (a Python wheel carrying a build as a
    #   .tar.xz or .tar.gz, such as portable-ffmpeg-full's FFmpeg): that member is what is
    #   unpacked into ``to``, ``strip`` and ``only`` naming its own members ("": the zip
    #   itself).
    member: str = ""
    # A tar archive of Debian packages (a project that publishes its build as a set of .debs
    #   in one archive, such as LibreOffice's): each .deb member of the archive is unpacked as a
    #   "deb" download is (its data archive only, never its control files or scripts) into
    #   ``to``, ``strip`` and ``only`` naming the packages' own paths.
    debs: bool = False
    # Its exact size in bytes, checked as it is downloaded (0: not pinned; the sha256 is).
    size: int = Field(default=0, ge=0)
    # npm-ci with a build only: placed after npm ci, into one package's folder under
    #   node_modules/ (``to``: node_modules/<package>/...): a native module's prebuilt binding
    #   as its own project publishes it (better-sqlite3's release), where the module looks for
    #   it, since npm ci runs no install script to fetch it. It only adds files: one that
    #   would replace a file npm ci installed is refused.
    after_packages: bool = False

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("a release download must be an https URL")
        return v

    @field_validator("sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA256.match(v):
            raise ValueError("a release download needs its sha256 (64 lower-case hex digits)")
        return v

    @model_validator(mode="after")
    def _where(self) -> Download:
        if self.unpack in ("file", "gz") or self.to:
            _inside(self.to, "a download's 'to'")
        if self.unpack in ("file", "gz") and self.strip:
            raise ValueError("only an archive's folders can be stripped")
        if self.only:
            if self.unpack in ("file", "gz"):
                raise ValueError("only an archive's members can be chosen ('only')")
            for member in self.only:
                _inside(member, "a download's 'only' member")
        if self.debs and self.unpack not in ("tar.gz", "tar.xz"):
            raise ValueError("a download of Debian packages ('debs') is a tar.gz or tar.xz")
        if self.member:
            if self.unpack != "zip" or not self.member.endswith((".tar.xz", ".tar.gz")):
                raise ValueError("a download's 'member' is a .tar.xz or .tar.gz inside a zip")
            _inside(self.member, "a download's 'member'")
        return self


# A Python environment of an entry's own beside its main one (install.environments), for
# what cannot share the main one: a package whose release needs another numpy or PyTorch, a
# service's SDK pinned with its own stack, or a package published only as source. Built at
# install time into envs/<name>/ of the installation (harness.entries.install
# _environments_into): its lockfile's wheels only, each checked against its hash, then each
# archive its ``builds`` names fetched by its sha256 and built into a wheel in a jail with no
# network on the pinned Zig, CMake and Ninja (harness.entries.py_source_build), its build
# requirements from ``build_requirements`` (wheels by hash, installed into a copy of the
# environment used for the build only). Part of the pin (lock_sha256).
class PyEnvironment(_Strict):
    lockfile: str
    # Its Python version ("3.12"); "": the installation's own (install.python).
    python: str = ""
    builds: str = ""
    build_requirements: str = ""
    # Whether it is a layer over the main environment: each finds the other's packages after
    #   its own (a .pth file in each naming the other's site-packages, by a path relative to
    #   it), so its lockfile holds only what the main one lacks, compiled with the main
    #   lockfile as its constraints (a library's plugins beside the scientific stack), and the
    #   main `python3` imports them too. Its Python is the main one's.
    layered: bool = False
    # Shared libraries its Python loads by their full path as it starts, before any package
    #   asks for them by name (a .pth file in it): for a package that loads a library by name
    #   from the system's library path, where the library is in fact the pinned interpreter's
    #   (tellurium's libroadrunner and libpython) or a wheel's (openslide-python and the
    #   openslide-bin wheel's libopenslide). Once loaded, the dynamic linker finds it by name.
    #   Each is "{prefix}/<path>" (the interpreter's own folder) or "{site}/<path>" (the
    #   environment's site-packages). Nothing changes the library path itself.
    preload: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _files(self) -> PyEnvironment:
        for what, v in (("lockfile", self.lockfile), ("builds", self.builds),
                        ("build_requirements", self.build_requirements)):
            if v:
                _inside(v, f"an environment's {what}")
        if self.build_requirements and not self.builds:
            raise ValueError("an environment's build_requirements are for its builds")
        if self.layered and self.python:
            raise ValueError("a layered environment runs on the main one's Python")
        for lib in self.preload:
            where, _, rest = lib.partition("/")
            if where not in ("{prefix}", "{site}") or not rest or ".." in Path(rest).parts \
                    or not re.fullmatch(r"[A-Za-z0-9_./+-]+", rest) or ".so" not in rest:
                raise ValueError(f"an environment's preload is a shared library under "
                                 f"{{prefix}}/ or {{site}}/: {lib!r}")
        if self.python and not re.fullmatch(r"3\.\d{1,2}", self.python):
            raise ValueError(f"an environment's python is a version such as 3.12: {self.python!r}")
        return self


# A program a release install builds from its pinned source, for a platform its project
# publishes no build for (AFL++, published only as source; LÖVE on Linux ARM): the source is
# one of the platform's downloads, unpacked into ``source`` (checked against its sha256 like
# any other), built in place by ``steps`` inside a sandbox of its own with no network
# (harness.entries.source_build), on pinned compilers and build tools only: the
# installation's own folders named in ``path`` (a pack's pinned LLVM, Rust or Make), then
# the pinned tools of config/toolchains.yaml named in ``toolchains`` (Zig as the C and C++
# compiler, CMake, Ninja). The computer's own compilers are hidden from it. Its installation
# folder is the sandbox's only writable place besides its scratch, seen at the path it
# will have once installed, so what it records of its own place is right.
class Build(_Strict):
    # What it builds, as the person reads it ("AFL++ 5.03c").
    name: str
    # The installation's folder holding its unpacked source (a download's ``to``), where
    #   ``steps`` run.
    source: str
    # Installation folders put first on its PATH, in order (its pinned compilers and tools).
    path: tuple[str, ...] = ()
    # Pinned tools of config/toolchains.yaml (harness.runtime.toolchains.PINNED_TOOLS) it
    #   builds with; "zig" gives cc, c++, ar and ranlib as the pinned Zig's, named by CC,
    #   CXX and AR; "ninja" is CMake's generator.
    toolchains: tuple[str, ...] = ()
    # Its build system's own documented settings ("{install}" is the installation, "{source}"
    #   its source folder), never where programs, packages or settings come from.
    env: dict[str, str] = Field(default_factory=dict)
    # The commands, in order, each a program found on its PATH and its arguments;
    #   "{install}" and "{source}" are filled in.
    steps: tuple[tuple[str, ...], ...]
    # What it must have made (paths in the installation), checked once it is done.
    makes: tuple[str, ...]

    @model_validator(mode="after")
    def _sound(self) -> Build:
        from harness.runtime.toolchains import PINNED_TOOLS

        _inside(self.source, "a build's source")
        for p in (*self.path, *self.makes):
            _inside(p, "a build's path or what it makes")
        bad = [t for t in self.toolchains if t not in PINNED_TOOLS]
        if bad or len(set(self.toolchains)) != len(self.toolchains):
            raise ValueError(f"a build's toolchains name pinned tools once each: {bad}")
        if not self.steps or any(not s or "/" in s[0] for s in self.steps):
            raise ValueError("a build's steps are commands found on its PATH, by name")
        if not self.makes:
            raise ValueError("a build names what it makes, so a build that made nothing fails")
        for name in self.env:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) or name in _BUILD_ENV_REFUSED \
                    or name.startswith(("LD_", "DYLD_", "HASKAP_", "PYTHON")):
                raise ValueError(f"a build's env may not set {name!r}: it would change where "
                                 "its programs, packages or settings come from")
        return self


# A licence the person reads and accepts in an entry's Setup before Haskap installs it (a
# vendor's SDK licence that its own installer would make them accept): its title as the vendor
# gives it, its text (a file of the entry's pinned source: its vendor terms record's text), and
# that text's sha256, so what is accepted is exactly what is pinned and a changed licence is
# asked again (harness.entries.licence_accept).
class Acceptance(_Strict):
    title: str
    file: str
    sha256: str

    @model_validator(mode="after")
    def _sound(self) -> Acceptance:
        _inside(self.file, "install.accept.file")
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256) or not self.title.strip():
            raise ValueError("install.accept names the licence's title and its text's sha256")
        return self


class Install(_Strict):
    # "none": nothing to install, only for a skill pack (its skills are read from its
    #   pinned source; its host entry is installed on its own).
    method: Literal["pip-venv", "npm-ci", "binary", "release", "none"]
    # pip-venv and npm-ci: the hash-locked lockfile, relative to the adapter folder. A
    #   release may have one too (with ``python``): a Python environment of its own beside
    #   its downloads, built the same way (an MCP server a pack gives its host).
    lockfile: str = ""
    python: str = ""
    node: str = ""
    # npm-ci: whether this platform's optional packages are installed too (npm ci without
    #   --omit=optional; each still checked against the lock's integrity hash, no install
    #   script run): a lock whose platform builds are optional packages, one per platform, as
    #   npm publishes native binaries (promptfoo's libsql and esbuild, the Codex binary
    #   @openai/codex runs). Off, as npm ci is run for every other entry.
    optional_packages: bool = False
    # release: the project's own Node package lock (a package-lock.json in its pinned source,
    #   beside its package.json), installed with npm ci (every package checked against the
    #   lock's integrity hashes, no install scripts run) on the pinned Node into the
    #   installation's node/ folder: a render engine the project's own tools run.
    node_lockfile: str = ""
    # pip-venv and release: Node packages its skills' scripts require (a pack whose
    #   instructions write Node scripts that require docx or pptxgenjs): a package-lock.json in
    #   the adapter folder (its package.json beside it), installed with npm ci on Haskap's
    #   pinned Node (every package checked against the lock's integrity hashes, no install
    #   scripts; this platform's optional packages, such as a prebuilt native module) into the
    #   installation's node-packages/ folder. Where the installation carries its own Node at
    #   node/bin/node, node/lib/node leads to those packages: Node's own global folder
    #   ($PREFIX/lib/node), so a script anywhere finds them with require().
    node_packages: str = ""
    # binary: the config/toolchains.yaml entry whose pinned, hash-checked binary runs.
    toolchain: str = ""
    # pip-venv: how the upstream source itself is used. "package": installed into the
    #   environment (its build backend must be in the lockfile; nothing is fetched to
    #   build it). "path": run from the read-only upstream folder on PYTHONPATH.
    source_use: Literal["package", "path"] = "package"
    # pip-venv with source_use "path": the upstream folder recorded as the environment's own
    #   install of the project (a dist-info naming it in direct_url.json, as `uv sync` records an
    #   editable install), so a client that asks which environment installs its checkout (Hermes
    #   Agent's own package manager, before it installs an extra a tool asks for) finds this one.
    #   Nothing of the folder is built, copied or changed; part of the pin.
    record_source: bool = False
    # npm-ci: npm run scripts the install runs, in order, to build the project's own
    #   compiled runtime from a copy of its pinned source (its devDependencies must be in
    #   the lockfile; the build runs offline, no install scripts, telemetry off). The copy
    #   with the build's output is the installation, so a project whose published build
    #   (dist/) is not in its source tree (e.g. a TypeScript package) runs from what it
    #   built. Empty: npm ci only, the dependencies and nothing built.
    build: tuple[str, ...] = ()
    # npm-ci with a build: environment variables its build steps are given, besides Haskap's
    #   own (offline, telemetry off), each a documented setting of the project's build tools
    #   (Next.js's NEXT_TELEMETRY_DISABLED; NEXT_FONT_GOOGLE_MOCKED_RESPONSES, which answers its
    #   web fonts from a file instead of the network). "{adapter}" in a value is the adapter's
    #   folder. A variable that would change where programs, packages or settings come from
    #   (PATH, HOME, NODE_OPTIONS, npm_config_*, ...) is refused.
    build_env: dict[str, str] = Field(default_factory=dict)
    # release: the project's own published build, by platform (PLATFORMS) and the
    #   program's path in the installation (the same on every platform).
    release: dict[str, Download] = Field(default_factory=dict)
    program: str = ""
    # release: the program's path on a platform where its project lays it out otherwise (the
    #   Unity editor is Unity.app/Contents/MacOS/Unity on a Mac), by platform; ``program``
    #   everywhere else.
    programs: dict[str, str] = Field(default_factory=dict)
    # release, pip-venv and npm-ci: pinned files it needs on every platform (a rule set, a
    #   database snapshot, a model's weights, fonts), each fetched by URL from a pinned
    #   revision and checked against its sha256 (and size) into the installation; part of
    #   the pin, so a changed one is another installation.
    data: tuple[Download, ...] = ()
    # More pinned downloads for one platform only, beside its build (a helper program
    #   the project runs and would otherwise download itself, such as ripgrep); for a pip-venv
    #   or npm-ci entry, its per-platform data files (a browser, a Node), installed like its
    #   data, the platforms named being the ones it runs on.
    extra: dict[str, tuple[Download, ...]] = Field(default_factory=dict)
    # release: programs built from their pinned source for one platform (Build), in order,
    #   after every download is placed; part of the pin.
    builds: dict[str, tuple[Build, ...]] = Field(default_factory=dict)
    # Pinned tools of config/toolchains.yaml it needs (harness.runtime.toolchains.PINNED_TOOLS:
    #   computer use's desktop driver), installed with it for this machine and readable in its
    #   jail; its adapter puts them where it looks for them.
    toolchains: tuple[str, ...] = ()
    # A licence the person must accept before it is installed (Google's Android SDK licence
    #   agreement), shown in its Setup with an Accept button (harness.entries.licence_accept);
    #   None for one that asks nothing.
    accept: Acceptance | None = None
    # pip-venv and a release with a lockfile: more Python environments of its own, by name
    #   (PyEnvironment), each at envs/<name>/ of the installation.
    environments: dict[str, PyEnvironment] = Field(default_factory=dict)
    # pip-venv and a release with a lockfile: the packages its main environment needs that
    #   their projects publish only as source, as an environment's ``builds`` (and their build
    #   requirements' lockfile): built at install time in a jail with no network on the pinned
    #   Zig, CMake and Ninja (harness.entries.source_build), installed into the main
    #   environment.
    source_builds: str = ""
    source_build_requirements: str = ""

    @field_validator("toolchains")
    @classmethod
    def _tools(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        from harness.runtime.toolchains import PINNED_TOOLS

        bad = [t for t in v if t not in PINNED_TOOLS]
        if bad or len(set(v)) != len(v):
            raise ValueError(f"install.toolchains names pinned tools once each: {bad}")
        return v

    @model_validator(mode="after")
    def _complete(self) -> Install:
        if self.method in ("pip-venv", "npm-ci") and not self.lockfile:
            raise ValueError(f"install.method {self.method} needs a lockfile")
        if self.source_build_requirements and not self.source_builds:
            raise ValueError("install.source_build_requirements are for its source_builds")
        for v in (self.source_builds, self.source_build_requirements):
            if v:
                _inside(v, "install.source_builds")
        if self.source_builds and not (self.method == "pip-venv"
                                       or (self.method == "release" and self.lockfile)):
            raise ValueError("install.source_builds are for install.method pip-venv or a "
                             "release with a lockfile")
        if self.environments:
            if not (self.method == "pip-venv" or (self.method == "release" and self.lockfile)):
                raise ValueError("install.environments are for install.method pip-venv or a "
                                 "release with a lockfile")
            bad = [n for n in self.environments
                   if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", n)]
            if bad:
                raise ValueError(f"install.environments names {bad} are not folder names")
        if self.method == "release" and self.lockfile and not self.python:
            raise ValueError("a release's Python environment needs a pinned python version")
        if self.method == "pip-venv" and not self.python:
            raise ValueError("install.method pip-venv needs a pinned python version")
        if self.method == "binary" and not self.toolchain:
            raise ValueError("install.method binary needs the toolchain it is pinned in")
        if self.build and self.method != "npm-ci":
            raise ValueError("install.build is for install.method npm-ci only")
        if self.method == "release":
            if not self.release:
                raise ValueError("install.method release needs a download for a platform")
            unknown = [p for p in self.release if p not in PLATFORMS]
            if unknown:
                raise ValueError(f"unknown release platforms {unknown} (known: "
                                 f"{', '.join(PLATFORMS)})")
            _inside(self.program, "install.program")
            unknown = [p for p in self.programs if p not in self.release]
            if unknown:
                raise ValueError(f"install.programs names platforms with no release: {unknown}")
            for p in self.programs.values():
                _inside(p, "install.programs")
            unknown = [p for p in self.extra if p not in self.release]
            if unknown:
                raise ValueError(f"install.extra names platforms with no release: {unknown}")
            unknown = [p for p in self.builds if p not in self.release]
            if unknown:
                raise ValueError(f"install.builds names platforms with no release: {unknown}")
        elif self.release or self.program or self.programs or self.node_lockfile or self.builds:
            raise ValueError("release, program, node_lockfile and builds are for "
                             "install.method release only")
        elif self.extra and self.method not in ("pip-venv", "npm-ci"):
            raise ValueError("extra is for install.method release, pip-venv and npm-ci only")
        elif self.extra:
            # A pip-venv or npm-ci entry's files for one platform each (its browser, its Node):
            # the platforms it names are the ones it runs on.
            unknown = [p for p in self.extra if p not in PLATFORMS]
            if unknown:
                raise ValueError(f"unknown install.extra platforms {unknown}")
        elif self.data and self.method not in ("pip-venv", "npm-ci"):
            raise ValueError("data is for install.method release, pip-venv and npm-ci only")
        if self.node_packages:
            _inside(self.node_packages, "install.node_packages")
            if Path(self.node_packages).name != "package-lock.json":
                raise ValueError("install.node_packages names a package-lock.json")
            if self.method not in ("pip-venv", "release"):
                raise ValueError("install.node_packages is for install.method pip-venv and "
                                 "release only")
        if self.node_lockfile:
            _inside(self.node_lockfile, "install.node_lockfile")
            if Path(self.node_lockfile).name != "package-lock.json":
                raise ValueError("install.node_lockfile names a package-lock.json")
        if self.build_env and not self.build:
            raise ValueError("install.build_env is for an npm-ci entry with a build only")
        for name in self.build_env:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) or name in _BUILD_ENV_REFUSED \
                    or name.startswith(("LD_", "NPM_", "NODE_", "DYLD_")):
                raise ValueError(f"install.build_env may not set {name!r}: it would change "
                                 "where the build's programs, packages or settings come from")
        for d in self.data:
            if d.after_packages:
                parts = Path(d.to or ".").parts
                if not self.build:
                    raise ValueError("a data file placed after the packages (after_packages) "
                                     "is for an npm-ci entry with a build only")
                if parts[:1] != ("node_modules",) or len(parts) < 2 or d.unpack == "deb":
                    raise ValueError("a data file placed after the packages lands in one "
                                     "package's folder: node_modules/<package>/...")
                continue
            # Beside the environment, never in it: a data file cannot replace what the
            # lockfile installed.
            if Path(d.to or ".").parts[:1] in (("venv",), ("node_modules",),
                                               ("package.json",), ("package-lock.json",)):
                raise ValueError(f"a data file may not land in {d.to!r}: that is the "
                                 "installation's own environment")
            if not d.to and self.method != "release":
                raise ValueError("a data file names where it lands in the installation "
                                 "('to')")
        return self


# The input name reserved for files from the person's Library (harness.record.library_inputs):
# an entry point that declares it ({name: library, kind: files, required: false}) is given
# the read-only copies of the Library items its step takes there, which harness.entries.run
# binds read-only, outside the working copy, and names in the task. Nothing else is ever bound
# to it (no earlier step's outputs, no documents to work on).
LIBRARY_INPUT = "library"


class Port(_Strict):
    name: str
    kind: str
    required: bool = True
    glob: str = ""

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        from harness.entries import kinds as artifacts

        if artifacts.get(v) is None:
            raise ValueError(f"unknown artifact kind {v!r}")
        return v


# An entry point that can act as a check of a result or the run's working copy (a host
# workflow's entry node with "check", harness.host.graph): ``findings`` names its output that
# holds what it found, a SARIF 2.1.0 log (kind scan-findings), which decides the check by the
# workflow's severity threshold (harness.checks.findings).
class PointCheck(_Strict):
    findings: str


class EntryPoint(_Strict):
    id: str
    summary: str = ""
    argv: tuple[str, ...] = ()
    shim: str = ""
    # A skill pack's entry point: the id of the entry point of its host entry it runs as,
    # with the pack's skills offered (harness.entries.packs); its argv and shim are empty.
    uses: str = ""
    inputs: tuple[Port, ...] = ()
    outputs: tuple[Port, ...]
    timeout_s: int = Field(default=3600, ge=10, le=7 * 24 * 3600)
    check: PointCheck | None = None
    # The most connections one run of this entry point takes, when fewer than its entry's
    # (models.max_connections): an orchestrator's entry point whose agents all run on one
    # connection (Ralph's build hats), with ``one_connection`` saying why in plain words. The
    # support rules refuse a second connection for it (harness.entries.support.second_refusal)
    # and its page says so. None: the entry's own.
    max_connections: Literal[1, 2] | None = None
    one_connection: str = ""
    # A long-lived service (a messaging gateway): Haskap runs it on its own, with no task and
    # under every control of a run, whenever what it needs is there, until the person turns it
    # off on its entry's page (harness.entries.services).
    service: bool = False
    # A service's accounts (some of its entry's ``accounts``): it runs once at least one of them
    # is connected with who may use it chosen (harness.entries.accounts, a field that ``allows``),
    # with the ones connected; with none it waits and its page says what to connect. Empty: it
    # needs no account.
    service_accounts: tuple[str, ...] = ()
    # What a person calls the service ("messaging gateway"), for its page's words. "": its id.
    service_name: str = ""
    # What the service lets the person do, as a sentence starts ("Messaging from your phone"),
    # for the catalog's quiet line of what that one feature needs ("Messaging from your phone
    # needs a Telegram bot, Discord bot or Slack app": harness.ui.catalog_needs). "": "Its
    # <service_name>".
    service_does: str = ""
    # Started by Haskap when one of its entry's scheduled jobs (kept in its home) is due
    # (harness.entries.schedules), with no task, under every control of a run.
    scheduled: bool = False
    # A skill pack's entry point's own brief (a file of its adapter folder), placed before the
    # task instead of the pack's (pack.brief): one pack whose entry points each set its engine
    # up differently (godogen's targets). "": the pack's.
    brief: str = ""

    @model_validator(mode="after")
    def _one_way_to_start(self) -> EntryPoint:
        if sum(map(bool, (self.argv, self.shim, self.uses))) != 1:
            raise ValueError(f"entry point {self.id!r} needs exactly one of argv or shim "
                             "(or, for a skill pack, uses)")
        if self.brief:
            if not self.uses:
                raise ValueError(f"entry point {self.id!r}: only a skill pack's entry point "
                                 "has a brief of its own")
            _inside(self.brief, f"entry point {self.id!r}'s brief")
        if not self.outputs:
            raise ValueError(f"entry point {self.id!r} produces nothing")
        lib = next((p for p in self.inputs if p.name == LIBRARY_INPUT), None)
        if lib is not None and (lib.kind != "files" or lib.required or lib.glob):
            raise ValueError(f"entry point {self.id!r}: its {LIBRARY_INPUT!r} input takes only "
                             "files from the person's Library: kind files, not required, no glob")
        if self.check is not None:
            port = next((p for p in self.outputs if p.name == self.check.findings), None)
            if port is None or port.kind != "scan-findings" or not port.required:
                raise ValueError(f"entry point {self.id!r}: its check's findings must be one "
                                 "of its required outputs, of kind scan-findings")
        if (self.service_accounts or self.service_name or self.service_does) \
                and not self.service:
            raise ValueError(f"entry point {self.id!r}: service_accounts, service_name and "
                             "service_does are a service's")
        if (self.max_connections == 1) != bool(self.one_connection.strip()):
            raise ValueError(f"entry point {self.id!r}: max_connections 1 is declared with "
                             "one_connection, the plain reason it takes one connection")
        return self


class ModelEnv(_Strict):
    base_url: str = ""
    key: str = ""
    model: str = ""


# The key connections a tool route or an interception may reach (the proxy serves each), and
# the vendor host each intercepted name stands for: its connection and the part of the path
# before the proxy's own (openrouter.ai's /api/v1/chat/completions is the proxy's
# /chat/completions on an OpenRouter grant).
TOOL_PROVIDERS = frozenset({"openrouter", "openai", "anthropic", "gemini", "kimi", "qwen",
                            "glm"})
INTERCEPT_HOSTS: dict[str, tuple[str, str]] = {
    "openrouter.ai": ("openrouter", "/api/v1"),
    "api.openai.com": ("openai", "/v1"),
    "api.anthropic.com": ("anthropic", ""),
    "generativelanguage.googleapis.com": ("gemini", ""),
    # Google Cloud Text-to-Speech, on the Gemini API key (harness.runtime.cloud_tts).
    "texttospeech.googleapis.com": ("gemini", ""),
    "api.moonshot.ai": ("kimi", "/v1"),
}
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# What a tool route's variables may never be: where programs, libraries and settings come
# from, Haskap's own, a way out.
_TOOL_ENV_REFUSED = frozenset({"PATH", "HOME", "TMPDIR", "SHELL", "LD_PRELOAD",
                               "LD_LIBRARY_PATH", "PYTHONPATH", "NODE_OPTIONS"})


# One tool route: a tool that reads the provider's address from ``base_url_env`` and its key
# from ``key_env``, given the run's proxy address and a grant token of the run on
# ``provider`` (the header of this module).
class ToolRoute(_Strict):
    provider: str
    base_url_env: str
    key_env: str
    # On a run on the sign-in plan of this provider's own family (the Claude plan for
    # "anthropic", the ChatGPT plan for "openai": PLAN_FAMILY), its calls are answered by that
    # plan's own client, re-hosted (harness.entries.rehost) on a grant of the run like any
    # other, so a tool that needs that family's model works on the plan alone, never with the
    # host's own sign-in and never with a key in the jail. Off: such a run reaches the
    # provider's key connection, as on every other run.
    plan: bool = False

    @model_validator(mode="after")
    def _sound(self) -> ToolRoute:
        if self.provider not in TOOL_PROVIDERS:
            raise ValueError(f"a tool route's provider must be one the proxy serves "
                             f"({', '.join(sorted(TOOL_PROVIDERS))}), not {self.provider!r}")
        for name in (self.base_url_env, self.key_env):
            if not _ENV_NAME.match(name) or name in _TOOL_ENV_REFUSED \
                    or name.startswith(("HASKAP_", "LD_")):
                raise ValueError(f"a tool route's variable {name!r} is not one it may set")
        if self.base_url_env == self.key_env:
            raise ValueError("a tool route names two variables")
        if self.plan and self.provider not in PLAN_FAMILY.values():
            raise ValueError(f"a tool route on a plan reaches a plan's own family "
                             f"({', '.join(sorted(PLAN_FAMILY.values()))}), not "
                             f"{self.provider!r}")
        return self


# The sign-in plans whose own client answers a tool route's calls of the plan's family
# (ToolRoute.plan), by the plan's connection kind.
PLAN_FAMILY = {"claude_sub": "anthropic", "chatgpt_sub": "openai"}


# Returns: ``routes`` and ``hosts`` when each is sound: no variable set twice, each host one
#   of MODEL_HOSTS that INTERCEPT_HOSTS maps, each once. Errors: ValueError.
def _model_tools(routes: tuple[ToolRoute, ...], hosts: tuple[str, ...]) -> None:
    names = [n for r in routes for n in (r.base_url_env, r.key_env)]
    if len(set(names)) != len(names):
        raise ValueError("tool_routes set a variable twice")
    if len(set(hosts)) != len(hosts):
        raise ValueError("intercept names a host twice")
    bad = sorted(h for h in hosts if h not in MODEL_HOSTS or h not in INTERCEPT_HOSTS)
    if bad:
        raise ValueError(f"intercept names hosts that are not model providers' Haskap can "
                         f"stand in for ({', '.join(sorted(INTERCEPT_HOSTS))}): {bad}")


class Models(_Strict):
    protocol: Literal["openai-chat", "openai-responses", "anthropic-messages", "litellm",
                      "none"]
    env: ModelEnv = ModelEnv()
    connections: dict[str, Route]
    # Its tools' own model calls, through the proxy on the run's grant (this module's header).
    tool_routes: tuple[ToolRoute, ...] = ()
    intercept: tuple[str, ...] = ()
    # How many connections one run of it may hold: 2 for an orchestrator whose agents may
    # come from two model families (each connection on a grant of its own, both on the run's
    # one budget: harness.entries.run); 1 for every other entry.
    max_connections: Literal[1, 2] = 1

    @model_validator(mode="after")
    def _tools(self) -> Models:
        _model_tools(self.tool_routes, self.intercept)
        if self.protocol == "none" and (self.tool_routes or self.intercept):
            raise ValueError("an entry that calls no model has no tool routes or interception "
                             "(they ride on the run's grant)")
        return self

    @field_validator("connections")
    @classmethod
    def _every_connection(cls, v: dict[str, str]) -> dict[str, str]:
        missing = [c for c in CONNECTIONS if c not in v]
        extra = [c for c in v if c not in CONNECTIONS]
        if missing or extra:
            raise ValueError("models.connections must name exactly "
                             f"{', '.join(CONNECTIONS)} (missing {missing}, unknown {extra})")
        return v


# The hosts of the model providers Haskap connects to. An entry's model requests go only
# through Haskap's proxy (on its grant, under the run's limits), so no entry may name one
# of these in network.hosts to reach it directly.
MODEL_HOSTS = frozenset({
    "api.openai.com", "chatgpt.com", "api.anthropic.com", "claude.ai", "platform.claude.com",
    "console.anthropic.com", "openrouter.ai", "api.moonshot.ai", "api.moonshot.cn",
    "api.kimi.com", "api.kimi.ai", "api.z.ai", "open.bigmodel.cn",
    "generativelanguage.googleapis.com", "texttospeech.googleapis.com", "api.mistral.ai",
    "api.deepseek.com", "api.x.ai", "api.groq.com", "api.together.xyz"})
# The most hosts one entry may reach besides the model proxy.
MAX_HOSTS = 32


class Network(_Strict):
    models: Literal["proxy-only", "native"] = "proxy-only"
    # Whether it needs web search: "haskap" for Haskap's search service, reached on a grant
    # of its own through its one way out (a research entry's retriever); "none" for none.
    search: Literal["none", "haskap"] = "none"
    # With search: haskap, whether it does nothing without web search (Vane answers only from
    # the web), rather than working with fewer sources; said on its card's search line.
    search_required: bool = False
    # Whether it reads web pages it names without searching: "haskap" for Haskap's fetch
    # alone (the search service's fetch, on a grant of its own that may not search,
    # harness.entries.search_service); search: haskap includes it. A skill pack's need is
    # its host's run's: the host agent is given Haskap's fetch as a tool.
    fetch: Literal["none", "haskap"] = "none"
    # Whether its model requests may ask the provider to search the web itself (OpenAI's
    # and Anthropic's web_search tools on the run's connection), each search recorded by
    # Haskap's proxy; refused otherwise.
    hosted_search: bool = False
    # Whether it makes images: its requests to OpenAI's Images API (/images/generations,
    # /images/edits) go through Haskap's proxy on its grant, paid by the connection that makes
    # images (an OpenAI API key) whatever the run's text model is, reserved and charged inside
    # the run's spending limit (harness.runtime.images); its model requests may ask for the
    # provider's own image tool, charged the same way. For a skill pack, its host is given the
    # proxy as OpenAI's address for its tools (OPENAI_BASE_URL, OPENAI_API_KEY: the grant).
    images: bool = False
    # Whether its own tools use Gemini's native API themselves (google-genai and the like:
    # generateContent, Google Search grounding, pictures and audio as material, speech, image
    # output): through Haskap's Gemini route on its grant, paid by the Gemini API key whatever
    # the run's text model is, reserved and charged inside the run's spending limit, its
    # searches counted and recorded (harness.runtime.gemini). Its tools find it at the proxy
    # (a tool route to "gemini", or its intercepted host).
    gemini: bool = False
    # Whether it makes speech with OpenAI's voices: its requests to OpenAI's speech API
    # (/audio/speech) go through Haskap's proxy on its grant, paid by an OpenAI API key whatever
    # the run's text model is, reserved and charged inside the run's spending limit per
    # character or per second of audio (harness.runtime.speech).
    speech: bool = False
    # The hosts the entry must reach itself (a vulnerability database, a package registry),
    # each on port 443 only, through the same single way out of its jail as the model proxy
    # (harness.entries.way_out): an allow-list of exactly these names.
    hosts: tuple[str, ...] = ()
    # Whether it reads arbitrary public web pages itself ("public": a link checker, a site
    # audit, a page's own assets), through the same single way out: any public address on
    # ports 80 and 443 only, by the rules of Haskap's fetch and the browser relay (private,
    # local, loopback, link-local and metadata addresses refused, each connection, so each
    # redirect, checked on its own), within the run's web limit, every connection recorded
    # (harness.entries.way_out). "none" (the default): only its hosts.
    web: Literal["none", "public"] = "none"
    # Whether it scans a target web application the person owns ("app": a vulnerability
    # scanner, a penetration tester), through the same single way out: exactly the target
    # address the person provides and confirms, any port, private/local addresses allowed
    # (the person's own dev server), every connection recorded (harness.entries.way_out).
    # "none" (the default): no target. The target URL is taken from the run's "target" input.
    target: Literal["none", "app"] = "none"
    # Whether it reaches hosts named by the run's own inputs (the remote MCP servers the person
    # or the plan gives GPT Researcher: its adapter's LaunchPlan.hosts), through the same single
    # way out: exactly those hosts, each on port 443 only, never a model provider's, recorded
    # with the run (adapter_control hosts_allowed) and each connection counted
    # (harness.entries.run). False (the default): only its own hosts.
    input_hosts: bool = False

    # Returns: ``v`` when every entry is a plain, distinct host name that is not a model
    #   provider's. Errors: ValueError naming the problem.
    @field_validator("hosts")
    @classmethod
    def _hosts(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        bad = [h for h in v if not _HOST.match(h)]
        if bad:
            raise ValueError(f"network.hosts must be plain host names: {bad}")
        if len(set(v)) != len(v):
            raise ValueError("network.hosts names a host twice")
        if len(v) > MAX_HOSTS:
            raise ValueError(f"network.hosts names more than {MAX_HOSTS} hosts")
        model = sorted(h for h in v if h in MODEL_HOSTS)
        if model:
            raise ValueError("network.hosts may not name a model provider's host (model "
                             f"requests go only through Haskap's proxy): {model}")
        return v


_DIGEST =re.compile(r"^sha256:[0-9a-f]{64}$")
_IMAGE_REF = re.compile(r"^(?P<registry>[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?)/"
                        r"(?P<repository>[a-z0-9]+([._-]{1,2}[a-z0-9]+)*"
                        r"(/[a-z0-9]+([._-]{1,2}[a-z0-9]+)*)*)$")


# The container image an entry that needs a container runs in (harness.runtime.container):
# ``ref`` is the registry and repository (no tag), ``digest`` the sha256 of its image index
# or of its Linux manifest, which pins every layer by its own sha256. ``tag`` is only shown
# to people; the digest is what is pulled.
class Image(_Strict):
    ref: str
    digest: str
    tag: str = ""

    # Returns: ``v`` when it is registry/repository. Errors: ValueError otherwise.
    @field_validator("ref")
    @classmethod
    def _ref(cls, v: str) -> str:
        if not _IMAGE_REF.match(v) or "." not in v.split("/", 1)[0]:
            raise ValueError("sandbox.image.ref must be registry/repository with no tag "
                             "(e.g. docker.io/library/python)")
        return v

    # Returns: ``v`` when it is sha256:<64 hex>. Errors: ValueError otherwise.
    @field_validator("digest")
    @classmethod
    def _digest(cls, v: str) -> str:
        if not _DIGEST.match(v):
            raise ValueError("sandbox.image.digest must be sha256:<64 hex digits>")
        return v


# A step name of a service stack ("postgres", "setup"), and what a stack step's settings may
# not set: where programs and libraries are found, or Haskap's own.
_STEP_NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_STACK_ENV_REFUSED = frozenset({"PATH", "BASH_ENV", "ENV", "NODE_OPTIONS"})
_STACK_ENV_REFUSED_PREFIXES = ("HASKAP_", "LD_", "PYTHONPATH", "PYTHONHOME")
# Every address a stack step is told of: its stack's own loopback, never anywhere else.
_URL_HOST = re.compile(r"[a-z][a-z0-9+.-]*://(?:[^/@\s]*@)?(\[[^\]]*\]|[^/:?\s]+)", re.IGNORECASE)
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "[::1]"})
# The placeholder in a stack step's setting that Haskap fills with a new random secret for
# each run (a server's master key), the same in every step that names it.
STACK_SECRET = "{secret}"


# One step of a skill pack's service stack (ServiceStack): a program of one of its pinned
# images, started by Haskap in a container of its own on the stack's private network
# (harness.runtime.service_stack). A service keeps running until the stack is torn down and
# is ready when its loopback ``port`` accepts (or when ``ready_file`` appears in the run's
# state folder); a job (``job``) runs to its end and must exit 0.
class StackStep(_Strict):
    name: str
    # The ref of one of the stack's images.
    image: str
    # The program and its arguments, as the image has them (its own entrypoint first when it
    #   needs one).
    argv: tuple[str, ...]
    # The user it runs as in its container (the image's own user: PostgreSQL refuses to run
    #   as root); every file of its image is its own there.
    user: int = 0
    workdir: str = "/"
    # Its own documented settings: never where programs or libraries are found, nothing of
    #   Haskap's, and every address in them its stack's own loopback. "{secret}" is filled
    #   with a random secret made for the run.
    env: dict[str, str] = Field(default_factory=dict)
    # A service: ready when 127.0.0.1:port accepts in its stack (1024 or above), or when
    #   ``ready_file`` (a plain file name) appears in the run's state folder.
    port: int = 0
    ready_file: str = ""
    job: bool = False
    # How long it may take to be ready (a service) or to finish (a job).
    timeout_s: int = Field(default=120, ge=1, le=1800)
    # Folders of its adapter bound read-only, by the path inside its container.
    mounts: dict[str, str] = Field(default_factory=dict)
    # Where the run's state folder (what its steps hand on, such as a token) is bound
    #   writable in its container, or "" for none.
    state: str = ""
    # Where the run's outputs folder is bound writable in its container: only for a job run
    #   at the stack's end (ServiceStack.end), or "" for none.
    outputs: str = ""
    # Folders of the stack's own, made empty for the run and shared by the steps that name
    #   them (a compose file's named volumes: the files Penpot's backend stores and its
    #   frontend serves), by the path inside its container: {path: volume name}.
    volumes: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _sound(self) -> StackStep:
        if not _STEP_NAME.match(self.name):
            raise ValueError(f"stack step {self.name!r} must be a short lower-case name")
        if not self.argv or not self.argv[0]:
            raise ValueError(f"stack step {self.name} names its program")
        bound = [*self.mounts, *self.volumes, *([self.state] if self.state else []),
                 *([self.outputs] if self.outputs else [])]
        for p in [self.workdir, *bound]:
            if not p.startswith("/") or posixpath.normpath(p) != p:
                raise ValueError(f"stack step {self.name}: {p!r} must be an absolute, normal "
                                 "path in its container")
        if len(set(bound)) != len(bound):
            raise ValueError(f"stack step {self.name} binds two folders at one place")
        for v in self.volumes.values():
            if not _STEP_NAME.match(v):
                raise ValueError(f"stack step {self.name}'s volume {v!r} must be a short "
                                 "lower-case name")
        for inside in bound:
            if inside.split("/")[1] in ("", "proc", "dev", "usr", "etc", "bin", "sbin", "lib",
                                        "lib64"):
                raise ValueError(f"stack step {self.name}: {inside!r} must be a folder of its "
                                 "own in its container, not a system place")
        for rel in self.mounts.values():
            _inside(rel, f"stack step {self.name}'s mount")
        if not 0 <= self.user <= 65535:
            raise ValueError(f"stack step {self.name}'s user must be a uid")
        if self.job and (self.port or self.ready_file):
            raise ValueError(f"stack step {self.name} is a job: it is done when it ends")
        if not self.job and not (self.port or self.ready_file):
            raise ValueError(f"stack service {self.name} says when it is ready (port or "
                             "ready_file)")
        if self.port and not 1024 <= self.port <= 65535:
            raise ValueError(f"stack step {self.name}'s port must be 1024 to 65535")
        if self.ready_file and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}",
                                                 self.ready_file) or not self.state):
            raise ValueError(f"stack step {self.name}'s ready_file is a plain file name in "
                             "the state folder it is given")
        bad = sorted(k for k in self.env if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", k)
                     or k in _STACK_ENV_REFUSED or k.startswith(_STACK_ENV_REFUSED_PREFIXES))
        if bad:
            raise ValueError(f"stack step {self.name}'s env may not set {bad}")
        for k, v in [*self.env.items(), *((f"argv[{i}]", a) for i, a in enumerate(self.argv))]:
            for host in _URL_HOST.findall(v):
                if host.lower() not in _LOOPBACK:
                    raise ValueError(f"stack step {self.name}: {k} names {host}, which is not "
                                     "its stack's own loopback")
        return self


# The MCP server of a service stack its host is given (Penpot's): its Streamable HTTP
# endpoint on a service's port, reached only through Haskap's gate outside the host's jail
# (harness.entries.stack_gate), which lets through only ``tools``, shows each call of a
# ``code_tools`` tool to Haskap's command check first (as the language it is), and adds the
# token the stack's setup left in the state folder (``token_file``) as the query parameter
# ``token_param``, so the host never holds it.
class StackMcp(_Strict):
    name: str
    port: int
    path: str = "/mcp"
    token_file: str = ""
    token_param: str = ""
    tools: tuple[str, ...]
    code_tools: dict[str, str] = Field(default_factory=dict)
    code_language: Literal["javascript"] = "javascript"

    @model_validator(mode="after")
    def _sound(self) -> StackMcp:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", self.name):
            raise ValueError("stack.mcp.name must be a short lower-case name")
        if not re.fullmatch(r"/[A-Za-z0-9/_-]{0,63}", self.path):
            raise ValueError("stack.mcp.path must be a plain path")
        if bool(self.token_file) != bool(self.token_param):
            raise ValueError("stack.mcp names its token's file and its parameter together")
        if self.token_param and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}",
                                                 self.token_param):
            raise ValueError("stack.mcp.token_param must be a plain name")
        if self.token_file and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}",
                                                self.token_file):
            raise ValueError("stack.mcp.token_file must be a plain file name")
        if not self.tools or len(set(self.tools)) != len(self.tools) or any(
                not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", t) for t in self.tools):
            raise ValueError("stack.mcp names the tools its host may call, each once")
        stray = [t for t in self.code_tools if t not in self.tools]
        if stray:
            raise ValueError(f"stack.mcp code_tools {stray} are not among its tools")
        return self


# A skill pack's service stack (sandbox.needs "service-stack"): services of its pinned
# images (Penpot's frontend, backend, exporter and MCP server, PostgreSQL and Valkey), each
# in a container of its own, started by Haskap for one run on a private network that only
# they share (loopback alone: nothing on it reaches anywhere else), all held together to
# ``memory_mb``, and torn down when the run ends (harness.runtime.service_stack). ``steps``
# run in order (each service ready before the next step); ``end`` are jobs run before the
# stack is torn down (exporting what was made into the run's outputs folder). Only on this
# computer so far.
class ServiceStack(_Strict):
    images: tuple[Image, ...]
    memory_mb: int = Field(ge=256, le=16384)
    steps: tuple[StackStep, ...]
    end: tuple[StackStep, ...] = ()
    mcp: StackMcp | None = None
    # Whether its services reach the hosts its manifest names (network.hosts) on port 443,
    # through the run's one way out (a gate that looks up and connects only those, recording
    # each connection: harness.runtime.service_stack, harness.entries.way_out); False: its
    # network reaches nowhere.
    egress: bool = False

    @model_validator(mode="after")
    def _sound(self) -> ServiceStack:
        refs = [i.ref for i in self.images]
        if not refs or len(set(refs)) != len(refs):
            raise ValueError("sandbox.stack.images names each pinned image once")
        names = [s.name for s in (*self.steps, *self.end)]
        if not self.steps or len(set(names)) != len(names):
            raise ValueError("sandbox.stack names its steps, each once")
        for s in (*self.steps, *self.end):
            if s.image not in refs:
                raise ValueError(f"stack step {s.name}'s image {s.image} is not one of "
                                 "sandbox.stack.images")
        for s in self.end:
            if not s.job:
                raise ValueError(f"stack end step {s.name} must be a job")
        if any(s.outputs for s in self.steps):
            raise ValueError("only a job at the stack's end is given the outputs folder")
        ports = [s.port for s in self.steps if s.port]
        if len(set(ports)) != len(ports):
            raise ValueError("two stack services listen on one port")
        if self.mcp is not None and self.mcp.port not in ports:
            raise ValueError("stack.mcp.port must be a port one of its services listens on")
        if self.mcp is not None and self.mcp.token_file and not any(
                s.state for s in self.steps):
            raise ValueError("stack.mcp's token comes from a step given the state folder")
        return self


class Sandbox(_Strict):
    workspace: Literal["rw", "ro", "none"] = "rw"
    # What else its sandbox must have (harness.entries.needs): "display", a virtual X
    # display of its own; "container", its image (``image``) as the jail's root
    # filesystem; "gpu", the GPU's device nodes (the same as compute.gpu "required");
    # "browser", a browser in a jail of its own, reached only through Haskap's relay on its
    # control channel (``browser``; harness.runtime.browser_relay); "service-stack", a
    # skill pack's stack of services on its pinned images (``stack``); "container-daemon", a
    # real container daemon for the containers its skills build and run (the pinned rootless
    # Podman in a sandbox of its own, with the Docker CLI and kind: harness.runtime
    # .podman_engine).
    needs: tuple[Literal["display", "container", "gpu", "container-engine", "container-daemon",
                         "browser", "service-stack"], ...] = ()
    # The pinned browser an entry that needs one is given (Chrome Headless Shell), as a path
    # inside its installation; only with that need. "": the browser Haskap pins for its relay on
    # every platform (config/toolchains.yaml relay_browser), installed with the entry.
    browser: str = ""
    # The plan sign-in an entry that is the plan's own client keeps in its sandbox when it
    # runs on that plan natively: "claude-code" is Claude Code's own configuration folder
    # (its sign-in, which Haskap never reads), bound read-write by the broker, which names
    # the folder itself.
    signin: Literal["", "claude-code"] = ""
    # Whether the servers it starts on loopback inside its jail (a dev server, a live-edit
    # server with its picker) may be opened by the person in their browser while it runs: a
    # bridge in its jail (adapters/_shared/injail/preview_bridge.py) lists the ports listening
    # there, and Haskap serves the one the person opens on the same port of this computer,
    # only to a browser holding the short-lived address a signed-in request made for it
    # (harness.ui.previews). On this computer only. For a skill pack, its host's run.
    preview: bool = False
    # Whether it keeps a home of its own across its runs (an agent that grows with use: what
    # it learns, its memory and the skills it writes), held by Haskap under its data root
    # (harness.entries.homes), bound read-write by the broker, which names the folder itself.
    home: bool = False
    # The host agents an orchestrator drives in a terminal (interactively, in tmux panes:
    # adapters/_shared/host_agents.py ``interactive``). "codex": Codex's terminal, which
    # runs only with Haskap's checked shell as the jail's login shell (LaunchPlan
    # .login_shell), given only on this computer so far (harness.entries.support).
    terminal_agents: tuple[Literal["claude-code", "codex"], ...] = ()
    # The pinned image of an entry that needs a container; only with that need.
    image: Image | None = None
    # The images an entry that starts containers of its own (sandbox.needs
    # "container-engine") may run, each pinned by digest: Haskap serves the entry a
    # Docker-compatible socket (harness.runtime.container_engine) that starts only these, as
    # Haskap's own container sandboxes. Only with that need.
    engine_images: tuple[Image, ...] = ()
    # A skill pack's service stack (sandbox.needs "service-stack"); only with that need.
    stack: ServiceStack | None = None

    # Returns: The sandbox, when its needs are distinct and an image is given exactly when
    #   a container is needed. Errors: ValueError naming the problem.
    @model_validator(mode="after")
    def _coherent(self) -> Sandbox:
        if len(set(self.needs)) != len(self.needs):
            raise ValueError("sandbox.needs names a need twice")
        if ("service-stack" in self.needs) != (self.stack is not None):
            raise ValueError("an entry that needs a service stack names its sandbox.stack, "
                             "and only such an entry does")
        if "container" in self.needs and self.image is None:
            raise ValueError("an entry that needs a container names its pinned "
                             "sandbox.image")
        if self.image is not None and "container" not in self.needs:
            raise ValueError("sandbox.image is only for an entry that needs a container")
        if "container-engine" in self.needs and not self.engine_images:
            raise ValueError("an entry that needs the container engine names its allowed "
                             "sandbox.engine_images (pinned by digest)")
        if self.engine_images and "container-engine" not in self.needs:
            raise ValueError("sandbox.engine_images is only for an entry that needs the "
                             "container engine")
        if "container-engine" in self.needs and "container" in self.needs:
            raise ValueError("an entry runs on a container image itself, or starts "
                             "containers of its own, not both")
        if "container-daemon" in self.needs and ({"container", "container-engine"}
                                                 & set(self.needs)):
            raise ValueError("an entry with the container daemon has no other container need")
        if self.browser and "browser" not in self.needs:
            raise ValueError("only an entry that needs a browser names a pinned sandbox.browser "
                             "(a path in its installation)")
        if self.browser:
            _inside(self.browser, "sandbox.browser")
        return self


class Compute(_Strict):
    local: bool = True
    # Whether it runs on a machine: in an Incus instance there, with the same controls
    # (harness.machines.placement).
    machine: bool = False
    # Whether its jail is given this computer's GPU device nodes: "optional" when there are
    # any, "required" refused without one (sandbox.needs "gpu" is the same as "required").
    gpu: Literal["none", "optional", "required"] = "none"
    memory_mb: int = Field(default=2048, ge=128)
    # The most processes and threads its whole jail may have at once (cgroup pids.max), or
    # None for no limit of its own. With it, the jail runs in a systemd user scope of its own
    # held to this and to memory_mb (harness.runtime.memory_limit), as a container entry's
    # does: a fork loop inside it stops there. An orchestrator that starts many programs (Gas
    # Town's town) declares one.
    max_tasks: int | None = Field(default=None, ge=16)
    # The computers it runs on (PLATFORMS), when fewer than its installation's: an entry
    # installed the same way everywhere (npm-ci, pip-venv) whose pinned files are one
    # platform's builds (promptfoo's libsql and esbuild, Chrome Headless Shell for Linux
    # x86-64). A release entry runs on the platforms it has a build for, which this may only
    # narrow. () for every platform its installation covers. The support rules refuse any
    # other (harness.entries.support), and its page says where it runs.
    platforms: tuple[str, ...] = ()

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        unknown = [p for p in v if p not in PLATFORMS]
        if unknown or len(set(v)) != len(v):
            raise ValueError(f"compute.platforms must name platforms once each from "
                             f"{', '.join(PLATFORMS)} (unknown: {unknown})")
        return v


# One cell of an entry's support matrix (a connection on a compute) its adapter does not
# support on purpose, with the plain reason its page shows: the only way a cell may be
# unsupported (tests/entries/test_contract.py holds every listed entry to every other cell,
# and refuses an exception the adapter would in fact support). The support rules refuse it
# with this reason (harness.entries.support).
class SupportException(_Strict):
    connection: str
    compute: tuple[Literal["local", "machine"], ...] = ("local", "machine")
    reason: str

    @model_validator(mode="after")
    def _sound(self) -> SupportException:
        if self.connection not in CONNECTIONS:
            raise ValueError(f"exception names connection {self.connection!r}, not one of "
                             f"{', '.join(CONNECTIONS)}")
        if not self.compute or len(set(self.compute)) != len(self.compute):
            raise ValueError("an exception names its compute (local, machine), each once")
        if len(self.reason.split()) < 4:
            raise ValueError("an exception gives its reason in plain words")
        return self


# A run modifier (harness.host.modifiers) its adapter does not honour on purpose, on every
# connection or one (``connection``), with the plain reason its page shows: the only way one
# may be refused for an entry beside what does not apply to it (a model for an entry that calls
# none).
class ModifierException(_Strict):
    modifier: str
    connection: str = ""
    reason: str

    @model_validator(mode="after")
    def _sound(self) -> ModifierException:
        if self.connection and self.connection not in CONNECTIONS:
            raise ValueError(f"modifier exception names connection {self.connection!r}")
        if len(self.reason.split()) < 4:
            raise ValueError("a modifier exception gives its reason in plain words")
        from harness.host import modifiers

        if self.modifier not in modifiers.KINDS:
            raise ValueError(f"there is no modifier {self.modifier!r}")
        return self


class ModifierSupport(_Strict):
    exceptions: tuple[ModifierException, ...] = ()

    @model_validator(mode="after")
    def _once(self) -> ModifierSupport:
        cells = [(x.modifier, x.connection) for x in self.exceptions]
        if len(set(cells)) != len(cells):
            raise ValueError("modifiers.exceptions names a modifier and connection twice")
        return self


# The model requests its adapter recommends for one run (harness.runtime.request_limit): the
# number used while the person leaves the limit at Recommended, never a cap on what they choose.
# ``per`` "agent": an orchestrator that gives the number to each of its agents' sessions, with
# no total of its own. An entry without ``limits`` has no recommended limit of requests.
class Limits(_Strict):
    requests: StrictInt = Field(ge=1, le=1_000_000)
    per: Literal["run", "agent"] = "run"


class Risk(_Strict):
    tier: Literal["R0", "R1", "R2", "R3"] = "R0"
    reasons: tuple[str, ...] = ()
    # What the person confirms, in their own words, before each run of a dual-use entry
    # starts ("I'm allowed to analyse the file I give it"): a plan or run that uses it waits
    # until they tick it for that run (harness.ui.plan_runs, harness.ui.host_runs.start_form),
    # and nothing of Haskap's ever confirms it for them. "" for an entry that asks none.
    confirm: str = ""


# How an entry uses one of the third-party accounts it declares (``accounts``): needed for
# its main work (``required``, ``why`` the feature it needs it for), or optional (``why``
# what connecting it adds). An account left out of ``account_use`` is optional, and its
# own description (harness.entries.accounts.Account.what) says what it adds.
class AccountUse(_Strict):
    required: bool = False
    why: str = ""


# Programs of the person's own an entry uses where they are installed, never needs (REA's
# Ghidra, IDA, JADX, Binwalk, TShark): their names, what works without them, and how to add
# them, said on its card's "Works best with" line.
class OptionalTools(_Strict):
    names: tuple[str, ...]
    without: str
    how: str


class Tests(_Strict):
    offline: tuple[str, ...] = ()
    live: tuple[str, ...] = ()


# The licence names of a program that may not be copied, only run as published.
PROPRIETARY = frozenset({"proprietary", "LicenseRef-proprietary"})

# The host agents a skill pack may run on: catalog entries that discover Agent Skills
# (SKILL.md folders) and are given a pack's skills by their adapters (harness.entries.packs).
PACK_HOSTS = ("claude-code", "codex", "opencode")
_TIER_ORDER = ("R0", "R1", "R2", "R3")


# One skill a pack offers: a folder of its pinned source holding a SKILL.md (the Agent
# Skills format), unmodified.
class PackSkill(_Strict):
    # The skill's name: its SKILL.md's ``name``, which hosts show and call it by.
    name: str
    # Its folder, relative to the pack's source ("." for a repository that is one skill).
    path: str
    # What the skill may do, by the tiers of an entry's risk: R0 only instructions and the
    # files it writes; R1 it also runs scripts it bundles (each command checked first); R2 it
    # also reaches a service with the person's account or key (its pack's accounts, through
    # Haskap's one way out); R3 it acts in the real world (publishes, orders, posts). Every
    # skill is offered with all it does; its tier says how far it reaches, and its pack's
    # risk tier covers its riskiest skill.
    risk: Literal["R0", "R1", "R2", "R3"] = "R0"
    # What of the skill does not work in the sandbox (an optional deploy step), in plain words.
    note: str = ""

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", v):
            raise ValueError(f"skill name {v!r} must be lower-case letters, digits and dashes")
        return v

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        p = Path(v)
        if not v or p.is_absolute() or ".." in p.parts:
            raise ValueError(f"a skill's path must be a folder inside the pack's source: {v!r}")
        return v


# A command name a pack's tool is called by on its host's PATH ("godot", "blender",
# "clang++", and a vendor's own capitalised name its instructions use: "Unity",
# "UnrealEditor-Cmd").
_TOOL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")


# An MCP server a pack gives its host (MCP for Blender's), served over stdio by a program of
# the pack's installation inside the host's jail. In ``args`` and ``env``, "{install}",
# "{source}" and "{adapter}" are the pack's installation, pinned source and adapter folder.
class PackMcp(_Strict):
    # The program, a path in the pack's installation ("venv/bin/python").
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] = Field(default_factory=dict)
    # The only tools of it the host may call (each allowed by name; the rest are refused).
    tools: tuple[str, ...]
    # Its tools that run code, by the argument holding the code: Haskap's command check sees
    #   each call before it runs, as it sees a shell command (the host's pre-tool hook).
    code_tools: dict[str, str] = Field(default_factory=dict)
    # The language of that code, which the check is shown it as: Python (`python3 -c ...`,
    #   MCP for Blender's scripts) or GDScript (a script Godot runs, Godot AI's).
    code_language: Literal["python", "gdscript"] = "python"

    @model_validator(mode="after")
    def _sound(self) -> PackMcp:
        _inside(self.command, "pack.mcp command")
        if not self.tools or len(set(self.tools)) != len(self.tools):
            raise ValueError("pack.mcp names the tools its host may call, each once")
        bad = [t for t in (*self.tools, *self.code_tools)
               if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", t)]
        if bad:
            raise ValueError(f"pack.mcp tools {bad} are not tool names")
        stray = [t for t in self.code_tools if t not in self.tools]
        if stray:
            raise ValueError(f"pack.mcp code_tools {stray} are not among its tools")
        return self


# A program of a skill pack that runs on one of its pinned images (sandbox.engine_images),
# not in its host's jail: its host calls it by its command name, and Haskap's container
# engine runs it in a container of that image that sees only its host's own writable places
# (with its host's covers), these read-only folders of the pack's installation, and no
# network; the command is checked first and held to the pack's memory limit
# (adapters/_shared/injail/container_tool.py, harness.entries.broker).
class PackContainerTool(_Strict):
    # The image it runs on: the ref of one of the pack's sandbox.engine_images.
    image: str
    # The program and its first arguments, as the image has them (its own entrypoint, when
    #   the image's program needs one: MLT's dumb-init and xvfb-run before melt).
    argv: tuple[str, ...]
    # Folders of the pack's installation bound read-only in its containers, by the path
    #   inside the container (a TeX tree of the packages the image lacks).
    mounts: dict[str, str] = Field(default_factory=dict)
    # Its own documented settings in its container, never a path where programs or
    #   libraries are found, a way out, a key or a token.
    env: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _sound(self) -> PackContainerTool:
        if not self.argv or not self.argv[0].startswith("/"):
            raise ValueError("pack.container_tools argv starts with the program's absolute "
                             "path in its image")
        for inside, rel in self.mounts.items():
            if not inside.startswith("/") or posixpath.normpath(inside) != inside \
                    or inside.split("/")[1] in ("", "proc", "dev", "tmp", "run", "usr", "etc",
                                                "bin", "sbin", "lib", "lib64"):
                raise ValueError(f"pack.container_tools mount {inside!r} must be a folder of "
                                 "its own in the container, not a system place")
            _inside(rel, "a pack.container_tools mount")
        bad = [k for k in self.env if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k)
               or k in _PACK_ENV_REFUSED or k.startswith(_PACK_ENV_REFUSED_PREFIXES)
               or k.endswith(_PACK_ENV_REFUSED_SUFFIXES)]
        if bad:
            raise ValueError(f"pack.container_tools env may not set {sorted(bad)}")
        return self


# What a pack's env may never set: Haskap's own, where programs and libraries are found, a way
# out, a key, a token, a model's address.
_PACK_ENV_REFUSED = frozenset({"PATH", "HOME", "TMPDIR", "SHELL", "USER", "LOGNAME", "PWD",
                               "BASH_ENV", "ENV", "DISPLAY", "XAUTHORITY", "NODE_OPTIONS"})
_PACK_ENV_REFUSED_PREFIXES = ("HASKAP_", "LD_", "PYTHON", "CLAUDE", "CODEX", "ANTHROPIC",
                              "OPENAI", "XDG_", "GIT_", "SSL_", "NO_PROXY")
_PACK_ENV_REFUSED_SUFFIXES = ("_PROXY", "_KEY", "_TOKEN", "_SECRET", "_BASE_URL", "_URL",
                              "_HOST", "_PATH")
# The one kind of path a pack's env may set: where a tool finds what the pack pinned in its own
# read-only installation (its value "{install}/..."), never a folder elsewhere and never a
# search path for programs or libraries: Playwright's browsers folder (the pinned browser
# build it starts, unpacked there); Godot's Android export's debug keystore (the one the
# Android SDK entry makes when it is installed).
_PACK_ENV_INSTALL_PATHS = frozenset({"PLAYWRIGHT_BROWSERS_PATH",
                                     "GODOT_ANDROID_KEYSTORE_DEBUG_PATH"})


# What a skill pack is: the host agents it runs on (in order of preference) and what it
# gives them: skills, and for a pack whose instructions run an engine, that engine's pinned
# programs (``tools``), its MCP servers (``mcp``) and a brief.
# A writable copy of a pack's pinned source its host works in (a project that writes its own
# state and output into its own tree): made by Haskap in the run's scratch before the host
# starts (harness.entries.packs.prepare_workdir), never written back to catalog_upstream/.
class PackWorkdir(_Strict):
    # The copy's folder name in the run's scratch.
    name: str
    # Folders in the copy where folders of the pack's installation are bound read-only in its
    #   host's jail (its installed packages, such as a render engine's node_modules,
    #   harness.entries.broker), by the path in the installation.
    links: dict[str, str] = Field(default_factory=dict)
    # Files of the adapter folder put over the copy's own (its configuration: limits Haskap
    #   sets, such as paid tools capped at nothing), by the path in the copy.
    files: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _paths(self) -> PackWorkdir:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", self.name):
            raise ValueError("pack.workdir.name must be a plain folder name")
        for where, what in [*self.links.items(), *self.files.items()]:
            _inside(where, "a pack.workdir path")
            _inside(what, "a pack.workdir source")
        return self


# What a pack that is a Claude Code plugin offers besides its skills: its own plugin agents
# and hooks, folders of its pinned source put in the plugin folder Haskap gives Claude Code
# (adapters/claude_code_adapter/runner.py), read-only, under the names Claude Code reads them
# by (agents/, hooks/hooks.json), with the folders its hooks run programs from beside them
# (${CLAUDE_PLUGIN_ROOT}/<name>). Claude Code only: Codex and OpenCode read skills alone, so on
# them the agents' roles run as the host's own sub-agents from the skills' prompts and the hooks
# do not run. Each agent may only narrow what Claude Code allows (its tools); each hook is a
# command of the pinned source, run beside Haskap's own hooks, never instead of them
# (harness.entries.packs.problems checks both).
class PackPlugin(_Strict):
    # Its agents folder in the source: Markdown files, one agent each.
    agents: str = ""
    # Its hooks folder in the source, holding hooks.json.
    hooks: str = ""
    # Other folders of the source its hooks run programs from, each found by its folder name
    #   at the plugin's root.
    folders: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _paths(self) -> PackPlugin:
        if not self.agents and not self.hooks:
            raise ValueError("pack.plugin names its agents or its hooks folder")
        for p in (self.agents, self.hooks, *self.folders):
            if p:
                _inside(p, "a pack.plugin folder")
        names = [Path(f).name for f in self.folders]
        if len(set(names)) != len(names) or set(names) & {"agents", "hooks", "skills",
                                                          "commands", ".claude-plugin"}:
            raise ValueError("pack.plugin folders are found by their names, each once, never "
                             "one Claude Code reads a plugin's parts from")
        if self.folders and not self.hooks:
            raise ValueError("pack.plugin folders are what its hooks run: name its hooks")
        return self


# A pack's own account with its vendor (Impeccable's), kept in a folder of Haskap's for this
# entry (harness.entries.vendor_signins) that is bound read-write into its host's jail on every run,
# its tools pointed at it by their own settings (``env``, "{account}" being the folder). The
# person signs in with the Sign in button on its page or plan card, which runs the vendor's own
# sign-in command (``signin``) in a sandbox of its own, its window opened on the person's
# screen or its questions in a guided terminal on the page (harness.entries.vendor_signin_session);
# Haskap never reads the credential: it reads only the vendor's own signed-in marker
# (``state_file``, a JSON file that holds no secret, whose ``state_key`` is true when signed in).
class PackAccount(_Strict):
    # The account as the person reads it ("Impeccable account").
    name: str
    # Whether the pack cannot do its work without it (Unity's editor needs its licence, SteamCMD
    #   uploads as the person's Steam account): a plan or run that uses it waits until the
    #   person signed in. False: optional, ``adds`` says what signing in adds.
    required: bool = False
    # What signing in adds, for an optional account ("signing in keeps your critiques and
    #   audits"); "" for a required one.
    adds: str = ""
    # The vendor (as the page says "Sign in to <vendor>"): "Unity", "Steam".
    vendor: str = ""
    # How its sign-in shows: "window" (the vendor's own window, opened on the person's screen:
    #   Unity Hub, Burp Suite) or "terminal" (its questions in a guided terminal on the page).
    signin_how: Literal["window", "terminal"] = "terminal"
    # A question asked before the sign-in starts, its answer put where ``signin`` says
    #   "{answer}" as one argument ("Your Steam account name"); "" for none.
    signin_asks: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    # Folders under a home where the vendor's own tools keep their sign-in, activation or
    #   licence, for tools that have no setting to keep it elsewhere (Unity's licence in
    #   .local/share/unity3d, SteamCMD's login in Steam/): each is kept in the account folder
    #   as home/<the same path> and bound read-write at that path in its host's jail home.
    #   The person's own sign-in command, run in their terminal, is given that folder as its
    #   home ("HOME={account}/home ..."), so it writes there.
    home: tuple[str, ...] = ()
    # The sign-in and sign-out commands, as words for the person's terminal: "{account}" is
    #   the folder, "{install}" the pack's installation.
    signin: str
    signout: str = ""
    # A glob in the folder for the vendor's signed-in marker, and its key; with no key, the
    #   marker's being there is the sign-in (a vendor whose marker is not JSON, such as a
    #   licence file; Haskap never reads it).
    state_file: str
    state_key: str = "signed_in"
    # A program that updates itself in its own folder (SteamCMD, published only as a bootstrapper
    #   that fetches the rest on its first run): {folder in the account folder: folder of its
    #   installation}, copied from the pinned installation once, when it is not there yet, and
    #   from then on the program's own, read-write (harness.entries.vendor_signins.seed).
    seed: dict[str, str] = Field(default_factory=dict)
    # Programs in the account folder its host runs by name (a seeded program's own launcher,
    #   which finds its folder from its own path): each started through a one-line launcher
    #   Haskap writes in the account folder, on its host's PATH.
    tools: dict[str, str] = Field(default_factory=dict)
    # Globs in the account folder for what a self-updating program's update leaves (SteamCMD's
    #   package manifests and its programs): after each run, the version they name and each
    #   file's sha256 are recorded, outside the folder the run can write
    #   (vendor_signins.record_update).
    version_files: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _sound(self) -> PackAccount:
        for rel in (*self.seed, *self.seed.values(), *self.tools.values(), *self.version_files):
            _inside(rel, "pack.account seed, tools and version_files")
        bad_tools = [n for n in self.tools if not _TOOL_NAME.match(n)]
        if bad_tools:
            raise ValueError(f"pack.account tools: {bad_tools} are not command names")
        bad = [k for k in self.env if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k)
               or k in _PACK_ENV_REFUSED or k.startswith(_PACK_ENV_REFUSED_PREFIXES)]
        if bad or not (self.env or self.home):
            raise ValueError(f"pack.account env must name its tools' own settings: {bad}")
        if self.env and not self.home and not any("{account}" in v for v in self.env.values()):
            raise ValueError("pack.account env points its tools at the account folder")
        for h in self.home:
            p = Path(h)
            if not h or p.is_absolute() or ".." in p.parts or h in (".", "./") \
                    or p.parts[0] in (".ssh", ".gnupg", ".haskap", ".claude", ".codex"):
                raise ValueError(f"pack.account home names a vendor's own folder under a home: "
                                 f"{h!r}")
        if not self.signin.strip():
            raise ValueError("pack.account signin is the vendor's own sign-in command")
        if ("{answer}" in self.signin) != bool(self.signin_asks):
            raise ValueError("pack.account signin_asks is the question whose answer is "
                             "{answer} in signin: name both or neither")
        if self.required and self.adds:
            raise ValueError("pack.account adds says what an optional account adds")
        p = Path(self.state_file)
        if not self.state_file or p.is_absolute() or ".." in p.parts:
            raise ValueError("pack.account state_file is a file in the account folder")
        return self


class Pack(_Strict):
    hosts: tuple[str, ...]
    skills: tuple[PackSkill, ...] = ()
    # The listed entry whose pinned source ``skills``' folders are in, when not this pack's own
    #   ("" for its own): a non-free entry that gives a free pack's skills for its vendor's
    #   program (Unity's editor for Game Dev Skills' unity-* skills), those skills read from
    #   that pack's source, unmodified at its pin and under its licence.
    skills_from: str = ""
    # Listed skill packs whose tools and settings its runs are given too, when the person has
    #   installed them (and accepted their licence, if they ask for one): a non-free companion
    #   that a free pack's skills use where it is there, never one it needs (Game Dev Skills'
    #   Godot exports Android builds with the Android SDK). Its tools come after the pack's own
    #   (a name the pack has is the pack's), its settings never over the pack's
    #   (harness.entries.broker, _companions).
    companions: tuple[str, ...] = ()
    # What each companion is used for, in the person's words ({"android-sdk": "Android
    #   export"}), said on its card's "Works best with" line beside a link to its card.
    companion_uses: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _companion_uses_named(self) -> Pack:
        stray = [c for c in self.companion_uses if c not in self.companions]
        if stray:
            raise ValueError(f"pack.companion_uses names entries not among its companions: "
                             f"{stray}")
        return self
    # Programs of the pack's own installation (install.method release: the engine its
    #   instructions run, such as Godot), by the command name its instructions call them by
    #   ({"godot": "<path in the installation>"}): each is bound read-only into its host's
    #   jail and found first on its PATH (harness.entries.broker).
    tools: dict[str, str] = Field(default_factory=dict)
    # Programs of its installation on some platforms only (PLATFORMS), by platform then
    #   command name: given as ``tools`` are where this computer is that platform (a program
    #   its project publishes for Linux alone, such as LibreOffice's Linux build, beside tools
    #   it has everywhere).
    platform_tools: dict[str, dict[str, str]] = Field(default_factory=dict)
    # A file in the pack's adapter folder whose text its host is given before the task: how
    #   the pack is used in Haskap's sandbox and where its outputs go. In it, "{outputs}" is
    #   the run's outputs folder and "{install}" the pack's installation
    #   (harness.entries.packs.brief).
    brief: str = ""
    # MCP servers it gives its host, by the name the host calls them by (harness.entries.packs
    #   .mcp_servers; adapters/claude_code_adapter/runner.py).
    mcp: dict[str, PackMcp] = Field(default_factory=dict)
    # Settings its tools read from the environment (their own documented switches, such as
    #   telemetry off), set in its host's jail beside the host's own (harness.entries.broker):
    #   never one of Haskap's or a control's (_PACK_ENV_REFUSED), never over one the host set.
    #   "{install}" in a value is the pack's read-only installation.
    env: dict[str, str] = Field(default_factory=dict)
    # Its own Python environment in its installation (install.method pip-venv: "venv"), for a
    #   pack whose scripts its host runs with `python3`: that environment's bin folder is put
    #   first on its host's PATH (after its tools), so `python3` is the environment's own, with
    #   its pinned packages (harness.entries.broker). A link to its python would not do: Python
    #   finds its environment beside the program it was started as.
    python: str = ""
    # A writable copy of its pinned source its host works in (PackWorkdir); its brief names it
    #   "{workdir}".
    workdir: PackWorkdir | None = None
    # Folders of its installation holding libraries its tools' builds link against (the ALSA
    #   and libudev files Bevy links against on Linux, from pinned packages), each with its
    #   pkg-config files in a pkgconfig/ folder inside: named to its host's builds by the
    #   broker, after the host's own, as PKG_CONFIG_PATH (their pkgconfig folders) and
    #   LIBRARY_PATH (the folders, where the C linker finds a library it is told to link).
    #   Only build-time search paths into the read-only installation; never where programs are
    #   loaded from (LD_LIBRARY_PATH stays refused). A pack pinned for several computers names
    #   each one's folder (x86_64-linux-gnu, aarch64-linux-gnu): only those this installation
    #   has are named.
    libraries: tuple[str, ...] = ()
    # Whether every program started in its host's jail is also checked at the kernel before
    # it runs (harness.runtime.execve_guard: refused unless Haskap's command check allows
    # it), beside the host's own hooks: for a pack whose tools run commands the host's hooks
    # never see (the commands a VHS tape types into its own shell). The host's controls stay
    # as they are; this only adds the exec check over the whole jail.
    exec_check: bool = False
    # Its programs that run on its pinned images rather than in its host's jail, by the
    #   command name its host calls them by (PackContainerTool): each a link first on its
    #   host's PATH to Haskap's container tool (harness.entries.broker).
    container_tools: dict[str, PackContainerTool] = Field(default_factory=dict)
    # Its Claude Code plugin's own agents and hooks (PackPlugin), for a pack that is one and
    #   runs on Claude Code; None for every other pack.
    plugin: PackPlugin | None = None
    # For a pack that is a marketplace of several Claude Code plugins (Trail of Bits'): the
    #   folders of its source each holding one plugin (.claude-plugin/plugin.json naming it),
    #   each offered whole as a plugin of its own under its own name, as its marketplace
    #   installs it (harness.entries.packs.pack_plugins): its skills, sub-agents, slash
    #   commands, hooks (each command a hook runs checked by Haskap first) and Workflow
    #   scripts, read-only. On Codex its sub-agents are agent roles and on OpenCode its
    #   sub-agents are agents and its commands commands (harness.entries.packs).
    plugins: tuple[str, ...] = ()
    # Its own account with its vendor, kept for the person by Haskap (PackAccount); None for
    #   a pack with none.
    account: PackAccount | None = None
    # Its tools' own model calls, through the proxy on its host's run's grant (this module's
    #   header: an own-client entry's ``models.tool_routes`` and ``models.intercept``).
    tool_routes: tuple[ToolRoute, ...] = ()
    intercept: tuple[str, ...] = ()
    # Where its tools read their own keys from a .env file, as a path under its host's home
    #   (".ppt-master/.env"): written for each run with the saved fields of the accounts its
    #   manifest declares (``accounts``, harness.entries.accounts) that the person connected,
    #   mode 0600 in the run's private scratch, and removed when the run ends; never in an
    #   environment, never logged. "" for a pack whose tools take none.
    accounts_env: str = ""
    # Host agents whose pinned client its scripts start as a command inside its host's jail
    # (skill-creator's `claude -p`): "claude-code" gives `claude`, the pinned Claude Code
    # under Haskap's controls (adapters/_shared/injail/nested_claude.py), its model requests
    # on the pack's "anthropic" tool route (a grant of the run; on the Claude plan, answered
    # by the plan's own client when the route is ``plan``). "codex" gives `codex`, the pinned
    # Codex under Haskap's controls (adapters/_shared/injail/nested_codex.py: `codex exec`,
    # `codex app-server` on stdio and `codex login status`), its model requests on the pack's
    # "openai" tool route (on the ChatGPT plan, answered by the plan's own client when the route
    # is ``plan``).
    clients: tuple[Literal["claude-code", "codex"], ...] = ()

    @field_validator("accounts_env")
    @classmethod
    def _accounts_env(cls, v: str) -> str:
        p = Path(v)
        if v and (p.is_absolute() or ".." in p.parts or v.endswith("/")):
            raise ValueError("pack.accounts_env is a file under its host's home")
        return v

    @model_validator(mode="after")
    def _sound(self) -> Pack:
        if not self.hosts or len(set(self.hosts)) != len(self.hosts):
            raise ValueError("pack.hosts must name its host entries, each once")
        if self.plugin is not None and "claude-code" not in self.hosts:
            raise ValueError("pack.plugin is a Claude Code plugin's agents and hooks: its "
                             "hosts include claude-code")
        if self.plugins:
            if "claude-code" not in self.hosts:
                raise ValueError("pack.plugins are Claude Code plugins: its hosts include "
                                 "claude-code")
            if self.plugin is not None:
                raise ValueError("a pack names its plugin (pack.plugin) or its plugins "
                                 "(pack.plugins), not both")
            for p in self.plugins:
                _inside(p, "a pack.plugins folder")
            if len(set(self.plugins)) != len(self.plugins):
                raise ValueError("pack.plugins names a folder twice")
        unknown = [h for h in self.hosts if h not in PACK_HOSTS]
        if unknown:
            raise ValueError(f"pack.hosts {unknown} are not host agents a pack runs on "
                             f"({', '.join(PACK_HOSTS)})")
        names = [s.name for s in self.skills]
        if len(set(names)) != len(names):
            raise ValueError("pack.skills must name its skills each once")
        if not names and not self.tools and not self.brief and not self.mcp \
                and not self.python:
            raise ValueError("pack.skills must name at least one skill (or the pack gives "
                             "its host tools and a brief)")
        bad = [n for n in self.mcp if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", n)]
        if bad:
            raise ValueError(f"pack.mcp names {bad} are not server names")
        for name, path in self.tools.items():
            if not _TOOL_NAME.match(name):
                raise ValueError(f"pack.tools: {name!r} is not a command name")
            _inside(path, f"pack.tools {name}")
        for plat, named in self.platform_tools.items():
            if plat not in PLATFORMS:
                raise ValueError(f"pack.platform_tools names an unknown platform {plat!r}")
            for name, path in named.items():
                if not _TOOL_NAME.match(name) or name in self.tools:
                    raise ValueError(f"pack.platform_tools: {name!r} is not a command name of "
                                     "its own")
                _inside(path, f"pack.platform_tools {plat} {name}")
        for name in self.container_tools:
            if not _TOOL_NAME.match(name) or name in self.tools:
                raise ValueError(f"pack.container_tools: {name!r} is not a command name of "
                                 "its own")
        if self.brief:
            _inside(self.brief, "pack.brief")
        if self.python:
            _inside(self.python, "pack.python")
        for path in self.libraries:
            _inside(path, "pack.libraries")
        if len(set(self.libraries)) != len(self.libraries):
            raise ValueError("pack.libraries names a folder twice")
        bad = [k for k, v in self.env.items() if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k)
               or k in _PACK_ENV_REFUSED or k.startswith(_PACK_ENV_REFUSED_PREFIXES)
               or (k.endswith(_PACK_ENV_REFUSED_SUFFIXES) and not (
                   k in _PACK_ENV_INSTALL_PATHS and v.startswith("{install}/")))]
        if bad:
            raise ValueError(f"pack.env may not set {sorted(bad)}: only its tools' own "
                             "settings, never Haskap's, a path, a proxy, a key or a token")
        _model_tools(self.tool_routes, self.intercept)
        if len(set(self.clients)) != len(self.clients):
            raise ValueError("pack.clients names a client twice")
        if "claude-code" in self.clients and not any(r.provider == "anthropic"
                                                     for r in self.tool_routes):
            raise ValueError("pack.clients claude-code reaches Anthropic's models on the "
                             "pack's anthropic tool route: name one")
        if "codex" in self.clients and not any(r.provider == "openai"
                                               for r in self.tool_routes):
            raise ValueError("pack.clients codex reaches OpenAI's models on the pack's openai "
                             "tool route: name one")
        return self

    # The highest risk tier of the skills it offers; a pack whose host runs its tools is R1
    # at least (each command checked first), as is one whose plugin hooks run its programs.
    @property
    def tier(self) -> str:
        tiers = [s.risk for s in self.skills] + (["R1"] if self.tools or self.mcp
                                                  or self.platform_tools
                                                  or self.python or self.container_tools
                                                  or (self.plugin and self.plugin.hooks)
                                                  or self.plugins
                                                  else ["R0"])
        return max(tiers, key=_TIER_ORDER.index)


# Model requests one run of an entry point made in Haskap's own tests and live checks, for
# a cost estimate before a person has runs of their own (harness.host.estimate, labelled
# "from Haskap's tests"): on which "route/model", how few and how many requests (Haskap's
# own safety checks of its commands included), over how many runs, and when and how it was
# measured; and, when it was timed, how few and how many minutes a run took (``minutes``: the
# graph's "usually about N min" before a person has runs of their own, harness.ui.step_details).
class Usage(_Strict):
    entry_point: str
    model: str
    requests: tuple[int, int]
    runs: int = Field(default=1, ge=1)
    measured: str
    minutes: tuple[float, float] | None = None

    @model_validator(mode="after")
    def _range(self) -> Usage:
        lo, hi = self.requests
        if lo < 0 or hi < lo:
            raise ValueError("usage requests must be [fewest, most], not negative")
        if self.minutes is not None and (self.minutes[0] < 0
                                         or self.minutes[1] < self.minutes[0]):
            raise ValueError("usage minutes must be [fewest, most], not negative")
        if "/" not in self.model:
            raise ValueError("usage model must be route/model")
        return self


# What a model cache may hold (Cache.holds): the Hugging Face Hub's cache (its
# models--<org>--<name>/ folders of blobs and snapshots), pointed at by HF_HUB_CACHE (and the
# older HUGGINGFACE_HUB_CACHE) in the run (harness.entries.entry_cache).
CACHE_HOLDS = ("huggingface-hub",)
# The variables the cache sets in its run, which no pack.env may set itself.
CACHE_ENV = ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE")
# The hosts a cache of each kind is filled from: an entry that keeps one reaches at least one.
CACHE_SOURCES = {"huggingface-hub": "huggingface.co"}
# A Hugging Face repository id: <owner>/<name>.
_HF_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


# One pinned revision a model cache keeps: a Hugging Face repository (a model's or a dataset's)
# at an immutable commit. Only files of these revisions stay in the cache between runs.
class CacheRevision(_Strict):
    repo: str
    revision: str
    kind: Literal["model", "dataset"] = "model"

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str) -> str:
        if not _HF_REPO.match(v) or ".." in v:
            raise ValueError(f"cache.revisions repo {v!r} is not a Hugging Face repository id "
                             "(owner/name)")
        return v

    @field_validator("revision")
    @classmethod
    def _revision(cls, v: str) -> str:
        if not _COMMIT.match(v):
            raise ValueError(f"cache.revisions revision {v!r} is not an immutable commit "
                             "(40 lower-case hex characters)")
        return v


# A model cache the entry keeps between its runs (harness.entries.entry_cache): files its run
# downloads itself that Haskap cannot pin by sha256 beforehand (gated weights whose hash only an
# approved account sees), kept in a folder of the entry's own under Haskap's data root, bound
# read-write into its jail at one fixed place (the only writable place it adds), checked
# against the sha256 Haskap recorded after the first download before every later run, and
# removed with its installation. ``holds`` is what it is (CACHE_HOLDS), ``what`` says in words
# what it keeps ("DeepSpot-M's weights"), ``revisions`` the pinned revisions it may keep:
# anything else written there is removed after each run.
class Cache(_Strict):
    holds: Literal["huggingface-hub"]
    what: str
    revisions: tuple[CacheRevision, ...]

    @model_validator(mode="after")
    def _named(self) -> Cache:
        if not self.what.strip():
            raise ValueError("cache.what says in words what it keeps")
        if not self.revisions:
            raise ValueError("cache.revisions names the pinned revisions it keeps")
        keys = [(r.kind, r.repo.lower()) for r in self.revisions]
        if len(set(keys)) != len(keys):
            raise ValueError("cache.revisions names each repository once")
        return self


class EntryManifest(_Strict):
    schema_: int = Field(alias="schema")
    id: str
    name: str
    summary: str
    outcome: str
    # "skill-pack": a set of Agent Skills run on a host agent entry (``pack``), which makes
    #   its model requests: it has no install of its own (``install.method: none``; a pack
    #   that gives its host an engine's programs installs them as a release) and no
    #   ``models`` (its host's), and every entry point ``uses`` one of its host's.
    kind: Literal["host-agent", "own-client", "skill-pack"]
    # The catalog shelf it sits on, and its group on a shelf that has groups
    # (harness.entries.shelves), chosen by hand. Required of every listed entry
    # (harness.entries.registry); None only for an adapter that is not listed.
    shelf: str | None = None
    group: str | None = None
    upstream: Upstream
    # The unmodified upstream copy, catalog_upstream/<id> (nonfree_upstream/<id> for a licence
    # that is not free: harness.entries.areas); None only for a proprietary program that may
    # not be copied (Claude Code), which is pinned by its binary's hash instead
    # (``install.method: binary``, its version in ``upstream.tag``).
    source: Source | None = None
    install: Install
    entry_points: tuple[EntryPoint, ...]
    # None only for a skill pack, whose host's routes are used.
    models: Models | None = None
    # A skill pack's hosts and skills (kind skill-pack only).
    pack: Pack | None = None
    # The host-agent entries (PACK_HOSTS) an orchestrator starts as its own sub-agents, each
    # that entry's pinned binary configured as its own adapter configures it
    # (adapters/_shared/host_agents.py): their installations are bound read-only into its
    # jail (harness.entries.broker), and a plan's own client among them lets it use that
    # plan natively (harness.entries.support). () for every other entry.
    agents: tuple[str, ...] = ()
    # The third-party accounts of its own it can use (harness.entries.accounts.ACCOUNTS ids: a
    # messaging bot, an image service's key), connected in Settings and handed to its run only
    # at run time; () for none.
    accounts: tuple[str, ...] = ()
    # How it uses each of them: needed (for which feature) or optional (what it adds)
    # (AccountUse); an account not named here is optional. Keys are among ``accounts``.
    account_use: dict[str, AccountUse] = Field(default_factory=dict)
    # Programs of the person's own it uses where they are installed (OptionalTools), or None.
    optional_tools: OptionalTools | None = None
    # Things a person should know before using it, in plain words, shown in its View workflow
    # (e.g. a part an outside service's terms keep Haskap from running); () for none.
    notices: tuple[str, ...] = ()
    network: Network = Network()
    sandbox: Sandbox = Sandbox()
    # The model cache it keeps between its runs (Cache), or None for none.
    cache: Cache | None = None
    compute: Compute = Compute()
    controls: dict[str, str]
    risk: Risk = Risk()
    tests: Tests = Tests()
    # What Haskap's own tests measured of its runs (for estimates; () when none).
    usage: tuple[Usage, ...] = ()
    # The cells of its support matrix it does not support on purpose, each with its reason
    # (SupportException); () for an entry that works on every connection and compute.
    exceptions: tuple[SupportException, ...] = ()
    # Its own steps, drawn by hand at a high level (harness.entries.entry_graph; Haskap's ring
    # around them is never written here). None: its graph is not drawn yet.
    graph: Graph | None = None
    # Where Haskap or the person can step in beside the points every entry has (between its
    # own steps, and inside the project: its hooks), and the connections on which a note
    # cannot reach it while it runs, each with its reason (harness.entries.injection). None:
    # only the points every entry has.
    injection: Injection | None = None
    # How its project's signals map to the steps of its graph (harness.entries.signals): its
    # model requests, tool calls, commands, files and log lines. None: the default mapping.
    signals: Signals | None = None
    # The run modifiers its adapter does not honour on purpose, each with its reason
    # (harness.host.modifiers; held by tests/entries/test_modifiers.py as connections are).
    modifiers: ModifierSupport | None = None
    # The model requests recommended for one run of it, or None (Limits).
    limits: Limits | None = None

    # Returns: ``v`` when each account is one Haskap knows (harness.entries.accounts), once.
    @field_validator("accounts")
    @classmethod
    def _accounts(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        from harness.entries.accounts import ACCOUNTS

        unknown = [a for a in v if a not in ACCOUNTS]
        if unknown or len(set(v)) != len(v):
            raise ValueError(f"accounts must name known accounts once each (unknown: {unknown}; "
                             f"known: {', '.join(ACCOUNTS)})")
        return v

    # Returns: self when its injection points and signal rules name steps of its graph.
    @model_validator(mode="after")
    def _steps_named(self) -> EntryManifest:
        from harness.entries import injection, signals

        bad = injection.problems(self) + signals.problems(self)
        if bad:
            raise ValueError("; ".join(bad))
        return self

    # Returns: self when its graph's own entry points are entry points it has.
    @model_validator(mode="after")
    def _graph_points(self) -> EntryManifest:
        if self.graph is not None:
            bad = sorted(set(self.graph.entry_points) - {p.id for p in self.entry_points})
            if bad:
                raise ValueError(f"graph.entry_points names entry points it does not have: {bad}")
        return self

    # Returns: self when its shelf and group are a shelf and one of its groups.
    @model_validator(mode="after")
    def _shelf(self) -> EntryManifest:
        from harness.entries import shelves

        if self.shelf is None:
            if self.group is not None:
                raise ValueError("a group is on a shelf: name the shelf too")
            return self
        why = shelves.problem(self.shelf, self.group)
        if why:
            raise ValueError(why)
        return self

    # Returns: self when each usage names one of its entry points.
    @model_validator(mode="after")
    def _usage_points(self) -> EntryManifest:
        ids = {p.id for p in self.entry_points}
        bad = sorted({u.entry_point for u in self.usage} - ids)
        if bad:
            raise ValueError(f"usage names entry points it does not have: {bad}")
        return self

    # Returns: self when no cell is excepted twice, a narrowed connection count belongs to an
    #   entry that takes two, and compute.platforms narrows a release's builds.
    @model_validator(mode="after")
    def _declared_limits(self) -> EntryManifest:
        cells = [(x.connection, c) for x in self.exceptions for c in x.compute]
        if len(set(cells)) != len(cells):
            raise ValueError("exceptions name a connection and compute twice")
        most = self.models.max_connections if self.models is not None else 1
        for p in self.entry_points:
            if p.max_connections is not None and p.max_connections >= most:
                raise ValueError(f"entry point {p.id!r}: max_connections narrows its entry's "
                                 f"({most}), so it is less")
        if self.install.method == "release" and self.compute.platforms:
            extra = [p for p in self.compute.platforms if p not in self.install.release]
            if extra:
                raise ValueError(f"compute.platforms {extra} have no release build")
        return self

    # Returns: The platforms it runs on: compute.platforms, else a release's builds, else its
    #   install.extra's, else every platform but Windows (DEFAULT_PLATFORMS).
    @property
    def platforms(self) -> tuple[str, ...]:
        if self.compute.platforms:
            return self.compute.platforms
        if self.install.method == "release":
            return tuple(p for p in PLATFORMS if p in self.install.release)
        if self.install.extra:
            return tuple(p for p in PLATFORMS if p in self.install.extra)
        return DEFAULT_PLATFORMS

    # Returns: The exception for ``connection`` on ``compute``, or None.
    def exception(self, connection: str, compute: str) -> SupportException | None:
        return next((x for x in self.exceptions
                     if x.connection == connection and compute in x.compute), None)

    # Returns: ``v`` when it names host agents (PACK_HOSTS), each once.
    @field_validator("agents")
    @classmethod
    def _agents(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(v)) != len(v) or any(a not in PACK_HOSTS for a in v):
            raise ValueError(f"agents must name host agents ({', '.join(PACK_HOSTS)}), "
                             "each once")
        return v

    @field_validator("schema_")
    @classmethod
    def _schema(cls, v: int) -> int:
        if v != SCHEMA:
            raise ValueError(f"manifest schema {v} is not {SCHEMA}")
        return v

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("id must be lower-case letters, digits and dashes")
        return v

    @field_validator("controls")
    @classmethod
    def _controls(cls, v: dict[str, str]) -> dict[str, str]:
        if "search_cap" in v:
            raise ValueError("controls.search_cap is now controls.search (blocked or recorded): "
                             "web search has no search limit, and each search is recorded")
        missing = [c for c in CONTROLS if c not in v]
        if missing:
            raise ValueError("every control must be delivered; missing: " + ", ".join(missing))
        unknown = [c for c in v if c not in DELIVERY]
        if unknown:
            raise ValueError("unknown controls: " + ", ".join(unknown))
        bad = [f"{c}={m}" for c, m in v.items() if m not in DELIVERY[c]]
        if bad:
            raise ValueError("no such delivery mechanism: " + ", ".join(bad))
        return v

    # The exact pin people are shown and runs record: the upstream commit, or for a
    # binary-pinned program its version.
    @property
    def pin(self) -> str:
        return self.upstream.commit or self.upstream.tag

    @model_validator(mode="after")
    def _coherent(self) -> EntryManifest:
        if self.source is None:
            if self.upstream.licence not in PROPRIETARY or self.install.method != "binary":
                raise ValueError("only a proprietary program pinned by its binary may have no "
                                 f"source; others keep it in catalog_upstream/{self.id}")
            if self.upstream.commit or not self.upstream.tag:
                raise ValueError("a binary-pinned entry names its pinned version in "
                                 "upstream.tag and no commit")
        else:
            # A source under a licence that is not free is kept apart, in nonfree_upstream/
            # (Debian's non-free area): the area is the licence's, never the manifest's choice.
            from harness.entries import areas

            folder = "catalog_upstream" if areas.is_free(self.upstream.licence) \
                else "nonfree_upstream"
            if self.source.path != f"{folder}/{self.id}":
                why = "" if folder == "catalog_upstream" else (
                    f" ({areas.shown(self.upstream.licence)} is not a free licence)")
                raise ValueError(f"source.path must be {folder}/{self.id}{why}")
            if self.upstream.kind == "vendor-terms":
                # A vendor's terms are its pin: no commit, the terms' date as its tag, and only
                # for terms that are not free.
                if self.upstream.commit or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",
                                                            self.upstream.tag):
                    raise ValueError("a vendor terms source has no upstream.commit and its "
                                     "terms' date (YYYY-MM-DD) as upstream.tag")
                if folder != "nonfree_upstream":
                    raise ValueError("a vendor terms source is under the vendor's own terms, "
                                     "which are not free")
            elif not self.upstream.commit:
                raise ValueError("upstream.commit is required with a source copy")
        if self.install.accept is not None and self.source is None:
            raise ValueError("install.accept's licence text is a file of the entry's pinned "
                             "source")
        ids = [e.id for e in self.entry_points]
        if len(ids) != len(set(ids)):
            raise ValueError("entry point ids must be unique")
        searches = self.network.search != "none" or self.network.hosted_search
        if self.network.search_required and self.network.search != "haskap":
            raise ValueError("network.search_required is for an entry with search: haskap")
        if searches and self.controls["search"] != "recorded":
            raise ValueError("an entry that searches delivers search as recorded (each search "
                             "in the run's Activity)")
        # A skill pack's run is a run of its host, whose search (a host agent's, through
        # Haskap: adapters/_shared/web_tool.py) is the run's: a pack that needs none itself
        # delivers its host's search control.
        if not searches and self.controls["search"] != "blocked" and not (
                self.kind == "skill-pack" and self.controls["search"] == "recorded"):
            raise ValueError("an entry without search delivers search as blocked")
        if self.pack is not None and self.pack.accounts_env and not self.accounts:
            raise ValueError("pack.accounts_env holds the keys of the accounts it declares "
                             "(accounts), and it declares none")
        stray = [a for a in self.account_use if a not in self.accounts]
        if stray:
            raise ValueError(f"account_use names accounts it does not declare: {stray}")
        if any(u.required and not u.why for u in self.account_use.values()):
            raise ValueError("account_use says what a required account is needed for (why)")
        for p in self.entry_points:
            extra = [a for a in p.service_accounts if a not in self.accounts]
            if extra:
                raise ValueError(f"entry point {p.id!r}: its service_accounts {extra} are not "
                                 "among the accounts the entry declares")
        if self.network.hosted_search and (self.models is None or self.models.protocol not in (
                "anthropic-messages", "openai-responses")):
            raise ValueError("network.hosted_search is for an entry whose requests speak "
                             "Anthropic Messages or the OpenAI Responses API, whose web_search "
                             "Haskap can bound per request and record")
        if self.models is not None and self.models.protocol == "none" and any(
                r != "unsupported" for r in self.models.connections.values()):
            raise ValueError("an entry that calls no model routes no connection")
        if self.models is not None and self.models.max_connections > 1 \
                and len(self.agents) < 2:
            raise ValueError("only an orchestrator with two host agents (agents) takes a "
                             "second connection (models.max_connections)")
        self._cache_coherent()
        self._pack_coherent()
        return self

    # A model cache is kept beside an installation of the entry's own (so Uninstall removes it
    # with it), is filled from a host the entry reaches, and is the only place its run's cache
    # variables point to.
    def _cache_coherent(self) -> None:
        if self.cache is None:
            return
        from harness.entries.install import REMOVABLE

        if self.install.method not in REMOVABLE:
            raise ValueError("a model cache (cache) is kept beside an installation of the "
                             "entry's own, removed with it (install.method "
                             f"{', '.join(REMOVABLE)})")
        source = CACHE_SOURCES[self.cache.holds]
        if source not in self.network.hosts and self.network.web != "public":
            raise ValueError(f"a {self.cache.holds} cache is filled from {source}, which its "
                             "network.hosts must name")
        env = dict(self.pack.env) if self.pack is not None else {}
        clash = sorted(k for k in CACHE_ENV if k in env)
        if clash:
            raise ValueError(f"pack.env sets {', '.join(clash)}, which its model cache sets")

    # A skill pack has its hosts' model routes and install, a source of its own, entry
    # points that each use a host's, and a risk tier no lower than its riskiest skill's; any
    # other entry has none of a pack's parts.
    def _pack_coherent(self) -> None:
        uses = [e.id for e in self.entry_points if e.uses]
        if self.sandbox.stack is not None and self.kind != "skill-pack":
            raise ValueError("a service stack (sandbox.stack) is given to a skill pack only "
                             "so far")
        if self.kind != "skill-pack":
            if self.pack is not None or self.models is None or uses \
                    or self.install.method == "none":
                raise ValueError("pack, entry points that use a host's, install.method none "
                                 "and a missing models are for a skill pack only; every "
                                 "other entry routes its own models")
            return
        if self.pack is None or self.models is not None or self.source is None:
            raise ValueError("a skill pack names its hosts and skills (pack), keeps its "
                             "pinned source (source), and has no models of its own")
        if self.pack.python and not (self.install.method == "pip-venv" or (
                self.install.method == "release" and self.install.lockfile)):
            raise ValueError("a skill pack's pack.python is its own Python environment "
                             "(install.method pip-venv, or a release with a lockfile)")
        self._pack_containers_coherent()
        mounted = [rel for t in self.pack.container_tools.values() for rel in t.mounts.values()]
        # A self-updating program's bootstrapper, seeded into its account folder (pack.account
        # seed: SteamCMD), is a tool of its installation too.
        if self.pack.account is not None:
            mounted += list(self.pack.account.seed.values())
        if self.pack.tools or self.pack.platform_tools or self.pack.mcp or self.pack.python \
                or mounted:
            # Its tools and servers are its own installation's programs, installed as
            # pinned: a release (an engine, and the environment its MCP server runs in), or,
            # for an engine that is Python alone, a hash-locked Python environment, or for one
            # that is Node packages, npm ci from its lockfile (the Excalidraw CLI).
            if self.install.method not in ("release", "pip-venv", "npm-ci"):
                raise ValueError("a skill pack with tools installs them as a release "
                                 "(install.method: release), a Python environment "
                                 "(pip-venv) or Node packages (npm-ci)")
            for plat, prog in ({"": self.install.program, **self.install.programs}.items()
                               if self.install.method == "release" else ()):
                # Its program on each platform is one of its tools there.
                given = (*self.pack.tools.values(), *(s.command for s in self.pack.mcp.values()),
                         *(self.pack.platform_tools.get(plat, {}).values() if plat else
                           (v for named in self.pack.platform_tools.values()
                            for v in named.values())))
                if prog not in given and not any(Path(rel) in Path(prog).parents
                                                 for rel in mounted):
                    raise ValueError("a skill pack's install.program must be one of its tools "
                                     "(or a file of a folder its container tools mount, or of "
                                     "the bootstrapper its account seeds)")
        elif self.install.method != "none":
            raise ValueError("a skill pack installs nothing (install.method: none) unless it "
                             "gives its host tools")
        if len(uses) != len(self.entry_points):
            raise ValueError("every entry point of a skill pack uses one of its host's")
        if _TIER_ORDER.index(self.risk.tier) < _TIER_ORDER.index(self.pack.tier):
            raise ValueError(f"risk.tier {self.risk.tier} is below its riskiest skill's "
                             f"({self.pack.tier})")
        if self.sandbox.stack is not None and self.sandbox.stack.egress \
                and not self.network.hosts:
            raise ValueError("a service stack with egress names the hosts it reaches "
                             "(network.hosts)")
        if self.sandbox.stack is not None and self.risk.tier == "R0":
            # Its host drives the stack's programs (code its MCP server runs among them).
            raise ValueError("a skill pack with a service stack is at least risk.tier R1")

    # A skill pack's container tools run on its own pinned images, given through the
    # container engine: it needs the engine exactly when it has them, and each names one of
    # its engine_images.
    def _pack_containers_coherent(self) -> None:
        tools = self.pack.container_tools
        if bool(tools) != ("container-engine" in self.sandbox.needs):
            raise ValueError("a skill pack needs the container engine (sandbox.needs "
                             "container-engine) exactly when it has pack.container_tools")
        refs = {i.ref for i in self.sandbox.engine_images}
        stray = sorted(n for n, t in tools.items() if t.image not in refs)
        if stray:
            raise ValueError(f"pack.container_tools {stray} name an image that is not one of "
                             "its sandbox.engine_images")


# Returns: The manifest in ``path``, checked.
# Errors: ValueError naming the file and every problem (a pydantic ValidationError is a
#   ValueError), or for a file that is not a YAML mapping.
def load(path: Path) -> EntryManifest:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a manifest (a YAML mapping)")  # noqa: TRY004
    try:
        return EntryManifest.model_validate(data)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
