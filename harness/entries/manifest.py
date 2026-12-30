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
#   in-jail forwarder (the jail's network made transparent, harness.platform.linux.netjail), which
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
import sys
import threading
from pathlib import Path, PurePosixPath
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
               "glm_sub", "copilot_sub", "antigravity_sub")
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
    # The pin the entry's Mac and Windows parts were made for (short_pin's form: the commit's
    # first 12 characters, or the tag when it has no commit): one for all of them, or
    # {platform: pin} where they differ. Whoever moves the pin on Linux leaves it as it is, so the
    # other systems step aside from the new version (EntryManifest.behind_on) until their parts
    # are looked at and scripts/other_systems.py records them. Every listed entry that names a Mac
    # or Windows says it (tests/platform/test_every_system.py); "" says nothing.
    other_systems: str | dict[str, str] = ""

    # The pin in the short form other_systems records.
    @property
    def short_pin(self) -> str:
        return self.commit[:12] or self.tag

    @field_validator("other_systems")
    @classmethod
    def _other_systems(cls, v: str | dict[str, str]) -> str | dict[str, str]:
        if isinstance(v, dict):
            wrong = [p for p in v if p not in PLATFORMS or p.startswith("linux-")]
            if wrong or not all(v.values()):
                raise ValueError("upstream.other_systems gives a pin for each Mac or Windows "
                                 f"platform it names (not {', '.join(wrong) or 'an empty one'})")
        return v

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
        if _escapes(v) or not v.startswith(("catalog_upstream/",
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


# Returns: This computer's platform as PLATFORMS names it (harness.entries.install.platform_key,
#   which imports this module).
def _platform_key() -> str:
    import platform

    arch = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(arch, arch)
    return f"{platform.system().lower()}-{arch}"
# What a build's env (Build.env) may never set: where the build's programs, packages and
# settings come from, and Haskap's own offline switches.
_BUILD_ENV_REFUSED = frozenset({"PATH", "HOME", "TMPDIR", "SHELL", "ENV", "BASH_ENV", "CI",
                                "DO_NOT_TRACK", "LANG", "PYTHONPATH", "XDG_CONFIG_HOME",
                                "XDG_CACHE_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR",
                                "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"})


# Returns: Whether manifest path ``v`` (written with /) is absolute or climbs out with "..":
#   read as the / path it is, and as this computer reads a path too (on Windows a drive, or a
#   "\\" separator; on Linux and macOS the same reading twice).
def _escapes(v: str) -> bool:
    return any(p.is_absolute() or p.drive or ".." in p.parts
               for p in (PurePosixPath(v), Path(v)))


# Returns: ``v`` when it is a relative path that stays inside the folder it is relative
#   to (no "..", not absolute, nothing of Haskap's own marker files).
def _inside(v: str, what: str) -> str:
    if not v or _escapes(v) or PurePosixPath(v).parts[0].startswith(".haskap"):
        raise ValueError(f"{what} must be a relative path inside the installation: {v!r}")
    return v


# What only Windows unpacks (a download's ``unpack``): an NSIS installer and a 7z archive (by the
# pinned 7-Zip) and a Windows Installer package (by the pinned lessmsi), each in its sandbox.
WINDOWS_PACKED = ("nsis", "7z", "msi")
# What only a Mac unpacks: a disk image, opened by macOS's own hdiutil.
MAC_PACKED = ("dmg",)


# One pinned download of a release install: where the project publishes it, its sha256
# (checked against the project's own published checksums or signature when it was pinned),
# how it is unpacked and where it lands in the installation. Nothing downloaded is ever run
# while installing.
class Download(_Strict):
    url: str
    sha256: str
    # "tar.gz", "tar.xz", "tar.bz2", "tar.zst" (a zstd-compressed tar, as MSYS2 publishes its
    #   Windows packages) and "zip": an archive unpacked into folder ``to`` ("" is the
    #   installation itself); "deb": a Debian package, its data archive unpacked the same
    #   way (its control files and scripts are never read or run); "file": kept as it is,
    #   at path ``to``; "gz": one gzip-compressed file, kept decompressed at path ``to`` (a
    #   project that publishes each file compressed, such as DuckDB's extensions); "nsis": a
    #   Windows installer (NSIS: the Tesseract and Ghostscript projects publish their Windows
    #   builds only so), its files unpacked into ``to`` by the pinned 7-Zip in Windows' sandbox,
    #   never run (harness.entries.install._un7zip), for a windows-* platform only; "7z": a 7z
    #   archive (ImageMagick publishes its portable Windows build only so), unpacked the same
    #   way, for a windows-* platform only; "msi": a Windows Installer package (The Document
    #   Foundation publishes LibreOffice for Windows only so), its files unpacked into ``to``
    #   under the folders it would install them in by the pinned lessmsi in Windows' sandbox,
    #   never installed and none of its actions run (harness.entries.install._unmsi), for a
    #   windows-* platform only; "dmg": a macOS disk image (LibreOffice and OrcaSlicer publish
    #   their Mac builds only so), opened read-only by macOS's own hdiutil and its files copied
    #   into ``to``, nothing in it run (harness.entries.install._undmg), for a darwin-*
    #   platform only.
    unpack: Literal["tar.gz", "tar.xz", "tar.bz2", "tar.zst", "zip", "deb", "file", "gz",
                    "nsis", "7z", "msi", "dmg"]
    to: str = ""
    # An archive's leading folders left out when it is unpacked (its one top folder named
    #   by version and platform), so the program has the same path on every platform.
    strip: int = Field(default=0, ge=0, le=6)
    # Only these members of an archive are unpacked (paths as the archive names them,
    #   before ``strip``), for a download of which an entry uses a small part (one
    #   platform's export templates of an engine's all-platform bundle); () unpacks all.
    only: tuple[str, ...] = ()
    # Members of an archive that are left out (shell-style patterns on the member's path as the
    #   archive names it, before ``strip``; "*" matches across folders), for a download whose
    #   parts no feature of the entry uses (the Fortran and MLIR compilers in an LLVM release
    #   an entry uses for its C and C++ tools). Applied after ``only``; () leaves out nothing.
    skip: tuple[str, ...] = ()
    # A zip whose one member is the archive meant (a Python wheel carrying a build as a
    #   .tar.xz or .tar.gz, such as portable-ffmpeg-full's FFmpeg; a conda package, whose files
    #   are its pkg-….tar.zst): that member is what is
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
    # Windows: each program and DLL it places that asks for a fixed address (a PE file whose
    #   header lacks DYNAMIC_BASE, its relocations kept) is marked to take the address Windows
    #   chooses for it instead, that bit of its header alone (harness.entries.pe_base). In an
    #   AppContainer, Haskap's jail, Windows loads such a file at a new address in every
    #   process; one it chooses is the same in each. An MSYS2 (Cygwin) program, whose fork
    #   copies the child's memory from its parent by address, can fork there only so (a pack's
    #   MSYS2 bash: sandbox.windows_msys). With ``only``, the files it names alone.
    shared_base: bool = False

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
        if self.skip and self.unpack in ("file", "gz"):
            raise ValueError("only an archive's members can be left out ('skip')")
        if self.unpack in WINDOWS_PACKED and self.member:
            raise ValueError("a Windows installer ('nsis', 'msi') or a 7z archive has no "
                             "'member' to unpack")
        if self.unpack in MAC_PACKED and self.member:
            raise ValueError("a macOS disk image ('dmg') has no 'member' to unpack")
        if self.debs and self.unpack not in ("tar.gz", "tar.xz"):
            raise ValueError("a download of Debian packages ('debs') is a tar.gz or tar.xz")
        if self.member:
            if self.unpack != "zip" \
                    or not self.member.endswith((".tar.xz", ".tar.gz", ".tar.zst")):
                raise ValueError("a download's 'member' is a .tar.xz, .tar.gz or .tar.zst "
                                 "inside a zip")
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
# A set of pinned files an entry uses only when a run asks for it (a larger model, another
# language's dictionary): fetched into Haskap's data store the first time a run asks (each
# file checked against its sha256 and size, as install.data's are), never at install, and
# laid out under its files' own names in a folder of its own (harness.entries.install
# .optional_ready), read-only in the entry's jail. A file may be an archive (zip, tar.gz,
# tar.xz: a dictionary its project publishes only as one archive), unpacked into its folder
# ``to`` inside the set as install.data's archives are.
# A file of a gated Hugging Face repository (one its publisher lets an account download only
# once that account accepts its licence: Stable Audio 3 small-sfx), pinned by what the Hub shows
# anyone of it at a commit: its path, its size and its git object id. A plain file's id is the
# git blob sha1 of its content; a Git LFS file's is the blob sha1 of its LFS pointer, which names
# the file's sha256, so the sha256 the Hub's API gives an account with access (its LFS metadata)
# is checked against the pin before the file is fetched, and the file against that sha256
# (harness.entries.install.fetch_optional, with the person's own token: OptionalData.account).
class HubFile(_Strict):
    url: str
    to: str
    size: int = Field(ge=0)
    # The git object id the Hub's tree shows for it (40 hex).
    oid: str
    # Whether it is a Git LFS file (its oid is its pointer's).
    lfs: bool = False
    unpack: Literal["file"] = "file"

    @model_validator(mode="after")
    def _sound(self) -> HubFile:
        if not re.fullmatch(r"https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{40}/\S+",
                            self.url) or not re.fullmatch(r"[0-9a-f]{40}", self.oid):
            raise ValueError(f"a gated Hub file is a huggingface.co resolve URL at a commit with "
                             f"its git object id: {self.url!r}")
        _inside(self.to, "a gated Hub file's 'to'")
        return self


class OptionalData(_Strict):
    # What it adds, in plain words ("Qwen3-ASR 1.7B: more accurate speech recognition").
    why: str
    # Its files, each by its sha256; for a set fetched with the person's account (``account``),
    #   the gated repository's files by their git object ids (HubFile).
    files: tuple[Download | HubFile, ...]
    # A skill pack's set its host's runs use without asking Haskap for it (a model its tools
    #   load from a folder pack.env names, "{optional:<name>}"): fetched before a run of the
    #   pack starts, the first time one may use it (harness.entries.run), a large one only once
    #   the person says yes on the run's page, then kept for every later run.
    first_use: bool = False
    # "nvidia": used only on an NVIDIA GPU (a CUDA model's weights), so fetched only for a run
    #   given one; "" for any run.
    gpu: Literal["", "nvidia"] = ""
    # The terms the person accepts before it is fetched, for weights under a licence that is
    #   not free (a research-only or community licence), as its publisher words them: the
    #   licence's name and its address; "" for none. Asked with the download (first_use).
    terms: str = ""
    # "<repo id>@<commit>": the set is that Hugging Face repo's snapshot at that commit, its
    #   files under their paths in the repo, so a pack's checkout (pack.checkout hub) lays it out
    #   as the Hub's own cache does (models--<org>--<name>/snapshots/<commit>/, refs/main), where
    #   a tool that loads the repo by its id finds it offline; "" for none.
    hub: str = ""
    # The revision its tool loads the ``hub`` repo by, when that is a tag rather than main
    #   (SOMA-X's get_assets_dir: nvidia/soma-x at "v0.3.3"): the cache's refs/<it> names the
    #   commit instead of refs/main, as the Hub's own download of that revision leaves it;
    #   "main" for main.
    hub_ref: str = "main"
    # Its files that are programs its tools run by their path (a project's bare binary:
    #   FBX2glTF), by their ``to``: each a read-only copy of the stored file that may be run
    #   (mode 0555), not a link to it.
    programs: tuple[str, ...] = ()
    # The account (harness.entries.accounts: "huggingface") whose token fetches a gated
    #   repository's files (HubFile, ``hub`` its repo and commit), only once the person has
    #   connected it and their account has accepted the repository's licence; "" for none.
    account: str = ""
    # The platforms it is for (PLATFORMS), when its programs or the environment that uses it
    #   are for those alone: elsewhere it is neither asked about nor fetched; () for every one.
    platforms: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _plain(self) -> OptionalData:
        unknown = sorted(set(self.platforms) - set(PLATFORMS))
        if unknown:
            raise ValueError(f"an optional data set names unknown platforms {unknown}")
        gated = [f for f in self.files if isinstance(f, HubFile)]
        if gated and (not self.account or not self.hub or len(gated) != len(self.files)):
            raise ValueError("an optional data set of gated Hub files names the account that "
                             "fetches them and its hub, and has no other files")
        if self.account and not gated:
            raise ValueError("an optional data set's account fetches gated Hub files")
        repo, _, commit = self.hub.partition("@")
        for f in gated:
            if not f.url.startswith(f"https://huggingface.co/{repo}/resolve/{commit}/"):
                raise ValueError(f"a gated Hub file is of the set's hub {self.hub}: {f.url}")
        stray = [p for p in self.programs
                 if p not in {d.to for d in self.files if d.unpack == "file"}]
        if stray:
            raise ValueError(f"an optional data set's programs are its plain files: {stray}")
        for d in self.files:
            if isinstance(d, HubFile):
                continue
            # (``member``: an archive inside one, as the FFmpeg wheel carries its programs.)
            if d.unpack not in ("file", "zip", "tar.gz", "tar.xz", "deb") or d.debs \
                    or (d.member and d.unpack != "zip") or not d.to or d.to.startswith("/") \
                    or ".." in d.to.split("/"):
                raise ValueError("an optional data set's files are plain files or archives "
                                 "(zip, tar.gz, tar.xz, deb) at a path inside it")
        if self.hub and not re.fullmatch(r"[A-Za-z0-9][\w.-]*/[\w.-]+@[0-9a-f]{40}", self.hub):
            raise ValueError(f"an optional data set's hub is <org>/<repo>@<commit>: {self.hub!r}")
        if not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,99}", self.hub_ref) or ".." in self.hub_ref \
                or (self.hub_ref != "main" and not self.hub):
            raise ValueError("an optional data set's hub_ref is a tag or branch name of its "
                             f"hub: {self.hub_ref!r}")
        return self


class PyEnvironment(_Strict):
    lockfile: str
    # Its Python version ("3.12"); "": the installation's own (install.python).
    python: str = ""
    builds: str = ""
    build_requirements: str = ""
    # Folders of the installation first on its builds' PATH (a pinned JDK's javac and jar,
    #   which python-javabridge builds with: ["jdk/bin"]; a pinned GNU Make for a setup.py that
    #   runs `make`: ["make/usr/bin"]). A release's downloads are placed before its environments
    #   are built; the installation is then read-only in the builds' jail, where a builds
    #   line's --env value may name it as {install} (JAVA_HOME={install}/jdk).
    build_path: tuple[str, ...] = ()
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
    #   Each is "{prefix}/<path>" (the interpreter's own folder), "{site}/<path>" (the
    #   environment's site-packages) or, for one installed in place later (``gpu`` or
    #   ``with_data``), "{install}/<path>" (the installation's own folder: a library built at
    #   install, such as godogen's PortAudio without a PulseAudio backend, found by sounddevice
    #   by its soname ahead of the computer's). Nothing changes the library path itself.
    #   Linux's and macOS's alone: on Windows nothing is preloaded, as a package there loads its
    #   DLLs from its own folder or the interpreter's (openslide-python finds the openslide-bin
    #   wheel's itself, libroadrunner the interpreter's python3.dll).
    preload: tuple[str, ...] = ()
    # The platforms it is installed on (install.platform_key: "linux-x64", "linux-arm64",
    #   "darwin-arm64"...); () for every platform the entry runs on. For an optional part that
    #   can be built only where Haskap has a sandbox to build in (a package published as source
    #   alone, which macOS cannot build confined): elsewhere the entry installs and runs without
    #   it, and says so.
    platforms: tuple[str, ...] = ()
    # "nvidia": an environment for an NVIDIA GPU (CUDA builds of PyTorch or ONNX Runtime with
    #   NVIDIA's libraries, several GB, under NVIDIA's own licence): installed only on a
    #   computer that has one (harness.entries.install.nvidia_here), with the entry or, when
    #   the GPU comes later, by installing the entry again or on the first run that is given
    #   it (install.gpu_environment), into envs/<name> of the installation, marked when whole;
    #   never on a computer without one. A layered one is a layer over the main environment
    #   for its own Python only: the main one never finds its packages. "" for every other.
    gpu: Literal["", "nvidia"] = ""
    # The pinned CUDA build toolchain its builds use in place of Zig (config/cuda-toolchains
    #   .yaml, by its CUDA version: "11.7"; harness.entries.cuda_toolchain): conda-forge's GCC
    #   as their C and C++ compiler, for PyTorch's libstdc++, and NVIDIA's nvcc with the CUDA
    #   runtime and headers as CUDA_HOME, for a package whose setup.py compiles a CUDA
    #   extension (OpenFold). Prepared when the environment is built, so only for a GPU
    #   environment (gpu: nvidia) with builds, or one installed with an optional data set
    #   (with_data) whose source builds need GCC itself (Kimodo's MotionCorrection, whose
    #   headers define their inlining macro for GCC and MSVC alone); "" for Zig.
    cuda: str = ""
    # The optional data set (install.optional_data) it is for, by name: a part of a tool
    #   collection the person accepts before it is fetched (godogen_assets, which has no
    #   licence). Not installed with the entry: installed once that set is here, by the first
    #   run after it is fetched or by installing the entry again (install.later_environment),
    #   into envs/<name>, marked when whole, as a GPU environment is (with ``gpu`` too, only
    #   where both are). "" for one installed with the entry.
    with_data: str = ""
    # Whether its publisher serves only its newest file at the address ``builds`` pins
    #   (paperclip.gxl.ai/paperclip.whl): once that is no longer the pinned file, the entry is
    #   installed without this environment, and says so, rather than not at all.
    moving: bool = False

    @model_validator(mode="after")
    def _files(self) -> PyEnvironment:
        if self.cuda and not ((self.gpu or self.with_data) and self.builds
                              and re.fullmatch(r"[0-9]+\.[0-9]+", self.cuda)):
            raise ValueError("an environment's cuda is a CUDA version (\"11.7\") for the builds "
                             "of a GPU environment (gpu: nvidia) or one installed with an "
                             "optional data set (with_data)")
        for what, v in (("lockfile", self.lockfile), ("builds", self.builds),
                        ("build_requirements", self.build_requirements)):
            if v:
                _inside(v, f"an environment's {what}")
        if self.moving and not (self.builds and not self.layered and not self.gpu
                                and not self.with_data):
            raise ValueError("an environment whose file moves on (moving) is one of its own with "
                             "builds")
        if self.build_requirements and not self.builds:
            raise ValueError("an environment's build_requirements are for its builds")
        if self.build_path and not self.builds:
            raise ValueError("an environment's build_path is for its builds")
        for folder in self.build_path:
            _inside(folder, "an environment's build_path folder")
        if self.layered and self.python:
            raise ValueError("a layered environment runs on the main one's Python")
        for lib in self.preload:
            where, _, rest = lib.partition("/")
            if where not in ("{prefix}", "{site}", "{install}") or not rest \
                    or ".." in Path(rest).parts \
                    or not re.fullmatch(r"[A-Za-z0-9_./+-]+", rest) or ".so" not in rest:
                raise ValueError(f"an environment's preload is a shared library under "
                                 f"{{prefix}}/, {{site}}/ or {{install}}/: {lib!r}")
            if where == "{install}" and not (self.gpu or self.with_data):
                raise ValueError("an environment preloads from {install}/ only when it is "
                                 "installed in place later (gpu or with_data)")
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
class NodeBuild(_Strict):
    # The folder of the pinned upstream source copied (a web app's frontend).
    source: str
    # Where the copy lands in the installation, built there.
    to: str
    # The adapter's package-lock.json (its package.json beside it) its packages are installed
    #   from by npm ci on the pinned Node (integrity hashes checked, no install scripts, this
    #   platform's optional packages).
    lockfile: str
    # The npm run scripts that build it, in order, offline.
    run: tuple[str, ...]
    # What it must have made, relative to ``to`` (its dist/), checked once it is built; its
    #   node_modules is removed then, so what it made is what stays.
    makes: tuple[str, ...]

    @model_validator(mode="after")
    def _sound(self) -> NodeBuild:
        _inside(self.to, "install.node_builds to")
        _inside(self.lockfile, "install.node_builds lockfile")
        if _escapes(self.source):
            raise ValueError(f"install.node_builds source must be inside the source: "
                             f"{self.source!r}")
        if Path(self.lockfile).name != "package-lock.json":
            raise ValueError("install.node_builds lockfile names a package-lock.json")
        if not self.run or not self.makes:
            raise ValueError("install.node_builds names the scripts it runs and what they make")
        for m in self.makes:
            _inside(m, "install.node_builds makes")
        return self


# A Bun project of its pinned source built at install (a release's bun_builds: gstack's compiled
# browser, PDF and design tools): its folder copied into the installation, its packages
# installed by the installation's own pinned Bun from the project's own bun.lock (bun install
# --frozen-lockfile --ignore-scripts: every package checked against the lock's integrity hash,
# the lock's own patches applied, no install script run), then each step run in the copy
# offline (no registry, no proxy, no telemetry), and what it must make checked. Its
# node_modules stays: the project runs from the copy. Upstream stays byte for byte; only the
# copy is built (harness.entries.install._bun_builds).
class BunBuild(_Strict):
    # What it builds, as the person reads it ("gstack's browser, PDF and design tools").
    name: str
    # The folder of the pinned source copied ("." for the whole repository).
    source: str = "."
    # Where the copy lands in the installation.
    to: str
    # The pinned Bun in the installation (one of its downloads), which installs and builds it.
    bun: str
    # The commands run in the copy, in order: a program on its PATH (the pinned Bun's folder,
    #   then /usr/bin and /bin) by name and its arguments; "{install}" is the installation
    #   being made, "{adapter}/<file>" a file of its adapter folder (Haskap's own shims it
    #   copies in), whose content is part of the pin.
    steps: tuple[tuple[str, ...], ...]
    # The commands run after ``steps`` on one platform alone, by its platform_key (on Windows:
    #   gstack's Chrome wrapper compiled to a program, since Windows runs no #! script by its
    #   name); the same rules as ``steps``.
    platform_steps: dict[str, tuple[tuple[str, ...], ...]] = Field(default_factory=dict)
    # What it must have made, paths in the installation, checked once it is built (on Windows a
    #   program Bun compiled is found with its .exe: harness.entries.install._bun_builds).
    makes: tuple[str, ...]
    # Whether ``source`` is a folder of the installation itself (a pinned download's ``to``: a
    #   project of another repository, fetched by the sha256 of its source archive, such as
    #   gstack's gbrain), built where it is (``to`` the same folder), not of the pinned source.
    installed: bool = False

    @model_validator(mode="after")
    def _sound(self) -> BunBuild:
        if self.installed:
            _inside(self.source, "install.bun_builds source")
            if self.source != self.to:
                raise ValueError("an installed bun build is built where it is: to is its source")
        _inside(self.to, "install.bun_builds to")
        _inside(self.bun, "install.bun_builds bun")
        if Path(self.source).is_absolute() or ".." in Path(self.source).parts:
            raise ValueError(f"install.bun_builds source must be inside the source: "
                             f"{self.source!r}")
        unknown = [p for p in self.platform_steps if p not in PLATFORMS]
        if unknown:
            raise ValueError(f"unknown install.bun_builds platform_steps platforms {unknown}")
        extra = [s for steps in self.platform_steps.values() for s in steps]
        if not self.steps or any(not s or "/" in s[0] for s in (*self.steps, *extra)):
            raise ValueError("install.bun_builds steps are commands found on its PATH, by name")
        if not self.makes:
            raise ValueError("install.bun_builds names what it makes")
        for m in self.makes:
            _inside(m, "install.bun_builds makes")
        for a in (a for st in (*self.steps, *extra) for a in st if "{adapter}" in a):
            if not a.startswith("{adapter}/"):
                raise ValueError("install.bun_builds names an adapter file as {adapter}/<file>")
            _inside(a.removeprefix("{adapter}/"), "install.bun_builds adapter file")
        return self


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
    # Files of its adapter folder (paths in it) the build is given, copied beside it into a
    #   folder its steps and env name as "{adapter}" (Haskap's own sources it builds with, such
    #   as Ralph Orchestrator's Windows stand-ins); their content is part of the pin.
    adapter_files: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _sound(self) -> Build:
        from harness.runtime.toolchains import PINNED_TOOLS

        _inside(self.source, "a build's source")
        for a in self.adapter_files:
            _inside(a, "a build's adapter file")
        named = [v for v in (*(a for st in self.steps for a in st), *self.env.values())
                 if "{adapter}" in v]
        if named and not self.adapter_files:
            raise ValueError("a build names {adapter} only with the adapter_files it is given")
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


# How an entry is installed (Install.method).
_METHOD = Literal["pip-venv", "npm-ci", "binary", "release", "none"]


class Install(_Strict):
    # "none": nothing to install, only for a skill pack (its skills are read from its
    #   pinned source; its host entry is installed on its own). Where ``platform_method`` names
    #   this computer's platform, its method there (``_here``).
    method: _METHOD
    # Its method on a platform where it is installed otherwise, by platform: a skill pack whose
    #   programs run on a pinned container image on Linux and are a release of its own on
    #   Windows (MLT: "none" with its image; on Windows, Shotcut's own build of melt, from
    #   ``release``) names that platform with its method there. Read when the manifest is read
    #   (``_here``): every platform is then named, the others with ``method`` as declared, and
    #   ``method`` is this computer's, so every reader of it (installing, sizes, the broker)
    #   sees this computer's. A release given this way names only platforms installed as one.
    platform_method: dict[str, _METHOD] = Field(default_factory=dict)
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
    # pip-venv, release: web frontends of its pinned source built at install (NodeBuild): each folder
    #   copied into the installation, its packages installed from the adapter's hash-locked
    #   lockfile, its build scripts run offline, and only what they made kept.
    node_builds: tuple[NodeBuild, ...] = ()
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
    # release: the project's own published build, by platform (PLATFORMS) and the
    #   program's path in the installation (the same on every platform).
    release: dict[str, Download] = Field(default_factory=dict)
    program: str = ""
    # release: the program's path on a platform where its project lays it out otherwise (the
    #   editor of a Mac app is <App>.app/Contents/MacOS/<App>), by platform; ``program``
    #   everywhere else.
    programs: dict[str, str] = Field(default_factory=dict)
    # release, pip-venv and npm-ci: pinned files it needs on every platform (a rule set, a
    #   database snapshot, a model's weights, fonts), each fetched by URL from a pinned
    #   revision and checked against its sha256 (and size) into the installation; part of
    #   the pin, so a changed one is another installation.
    data: tuple[Download, ...] = ()
    # Pinned files it fetches only when a run asks for them, by name (OptionalData): not part
    #   of the installation's pin.
    optional_data: dict[str, OptionalData] = Field(default_factory=dict)
    # More pinned downloads for one platform only, beside its build (a helper program
    #   the project runs and would otherwise download itself, such as ripgrep); for a pip-venv
    #   or npm-ci entry, its per-platform data files (a browser, a Node), installed like its
    #   data, the platforms named being the ones it runs on.
    extra: dict[str, tuple[Download, ...]] = Field(default_factory=dict)
    # release: programs built from their pinned source for one platform (Build), in order,
    #   after every download is placed; part of the pin.
    builds: dict[str, tuple[Build, ...]] = Field(default_factory=dict)
    # release: Bun projects of its pinned source built at install on its own pinned Bun
    #   (BunBuild), after every download is placed and its builds are made; part of the pin.
    bun_builds: tuple[BunBuild, ...] = ()
    # Pinned tools of config/toolchains.yaml it needs (harness.runtime.toolchains.PINNED_TOOLS:
    #   computer use's desktop driver), installed with it for this machine and readable in its
    #   jail; its adapter puts them where it looks for them.
    toolchains: tuple[str, ...] = ()
    # A licence the person must accept before it is installed (Google's Android SDK licence
    #   agreement), shown in its Setup with an Accept button (harness.entries.licence_accept);
    #   None for one that asks nothing.
    accept: Acceptance | None = None
    # Emulators of its installation, by platform then machine ({"linux-arm64": {"x86_64":
    #   "x86-64/qemu-x86_64"}}): on that platform, a jail it is given to (its own, or the host's
    #   it is a pack, requirement or companion of) runs that machine's programs through it,
    #   registered in the jail's own binfmt_misc (harness.runtime.binfmt_jail), for a vendor
    #   that publishes its programs for that machine alone (Google's Android SDK for Linux
    #   x86-64). Each a pinned download of this platform.
    emulators: dict[str, dict[str, str]] = Field(default_factory=dict)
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

    # Returns: ``data`` with ``platform_method`` naming every platform (``method`` as declared
    #   for those it leaves out) and this platform's as its ``method``; unchanged without one.
    # Errors: ValueError for a platform that is not one of PLATFORMS.
    @model_validator(mode="before")
    @classmethod
    def _here(cls, data):
        if not isinstance(data, dict) or not data.get("platform_method"):
            return data
        given = data["platform_method"]
        unknown = [p for p in given if p not in PLATFORMS]
        if unknown:
            raise ValueError(f"install.platform_method names unknown platforms {unknown}")
        every = {p: given.get(p, data.get("method")) for p in PLATFORMS}
        return dict(data, platform_method=every, method=every[_platform_key()])

    # Returns: The platforms it is a release on: those of its downloads, or of its builds when it
    #   downloads nothing (a program built on Haskap's own pinned tools alone).
    @property
    def release_platforms(self) -> tuple[str, ...]:
        return tuple(self.release or self.builds)

    # Returns: Its method on platform ``plat`` (``platform_method``'s, else ``method``).
    def method_on(self, plat: str) -> str:
        return self.platform_method.get(plat, self.method)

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
        for plat, by_machine in self.emulators.items():
            if plat not in PLATFORMS or not plat.startswith("linux-"):
                raise ValueError(f"install.emulators names a Linux platform: {plat!r}")
            for machine, program in by_machine.items():
                if machine not in ("x86_64", "aarch64") or plat.endswith(
                        {"x86_64": "-x64", "aarch64": "-arm64"}[machine]):
                    raise ValueError(f"install.emulators: {machine!r} on {plat} is not "
                                     "another machine (x86_64 or aarch64)")
                _inside(program, "install.emulators program")
        if self.method in ("pip-venv", "npm-ci") and not self.lockfile:
            raise ValueError(f"install.method {self.method} needs a lockfile")
        if self.source_build_requirements and not self.source_builds:
            raise ValueError("install.source_build_requirements are for its source_builds")
        # A release's Python environment holds its lockfile's packages; its pinned source is
        # read where it is, never installed as a package (it is the release's, not a project
        # the installer could build).
        if self.method == "release" and self.lockfile and self.source_use != "path":
            raise ValueError("a release with a lockfile runs its source from where it is: "
                             "install.source_use: path")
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
            stray = sorted({e.with_data for e in self.environments.values() if e.with_data}
                           - set(self.optional_data))
            if stray:
                raise ValueError(f"install.environments' with_data names optional data it "
                                 f"does not have: {stray}")
            if any(e.with_data and e.layered for e in self.environments.values()):
                raise ValueError("an environment installed with an optional data set is not "
                                 "a layer over the main one")
        if self.method == "release" and self.lockfile and not self.python:
            raise ValueError("a release's Python environment needs a pinned python version")
        if self.method == "pip-venv" and not self.python:
            raise ValueError("install.method pip-venv needs a pinned python version")
        if self.method == "binary" and not self.toolchain:
            raise ValueError("install.method binary needs the toolchain it is pinned in")
        if self.build and self.method != "npm-ci":
            raise ValueError("install.build is for install.method npm-ci only")
        # The platforms it is a release on (its method there; every platform for a release).
        releasing = {p for p in PLATFORMS if self.method_on(p) == "release"}
        if self.method == "release" or releasing:
            if not self.release_platforms:
                raise ValueError("install.method release needs a download for a platform")
            unknown = [p for p in self.release if p in PLATFORMS and p not in releasing]
            if unknown:
                raise ValueError(f"install.release names platforms not installed as a release "
                                 f"there (install.platform_method): {unknown}")
            unknown = [p for p in self.release_platforms if p not in PLATFORMS]
            if unknown:
                raise ValueError(f"unknown release platforms {unknown} (known: "
                                 f"{', '.join(PLATFORMS)})")
            _inside(self.program, "install.program")
            unknown = [p for p in self.programs if p not in self.release_platforms]
            if unknown:
                raise ValueError(f"install.programs names platforms with no release: {unknown}")
            for p in self.programs.values():
                _inside(p, "install.programs")
            unknown = [p for p in self.extra if p not in self.release_platforms]
            if unknown:
                raise ValueError(f"install.extra names platforms with no release: {unknown}")
            unknown = [p for p in self.builds if p not in self.release_platforms]
            if unknown:
                raise ValueError(f"install.builds names platforms with no release: {unknown}")
        elif self.release or self.program or self.programs or self.node_lockfile or self.builds \
                or self.bun_builds:
            raise ValueError("release, program, node_lockfile, builds and bun_builds are for "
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
        # A Windows installer and a 7z archive are unpacked on Windows alone (by the pinned
        # 7-Zip or lessmsi, in its sandbox).
        seven = [plat for plat, d in self.release.items() if d.unpack in WINDOWS_PACKED
                 and not plat.startswith("windows-")]
        seven += [plat for plat, ds in self.extra.items() for d in ds
                  if d.unpack in WINDOWS_PACKED and not plat.startswith("windows-")]
        if seven or any(d.unpack in WINDOWS_PACKED for d in self.data):
            raise ValueError("a Windows installer ('nsis', 'msi') or a 7z archive is a download "
                             "for a windows-* platform only"
                             f"{': ' + ', '.join(sorted(set(seven))) if seven else ''}")
        # A disk image is opened on a Mac alone (by its own hdiutil).
        images = [plat for plat, ds in [*((p, (d,)) for p, d in self.release.items()),
                                        *self.extra.items()]
                  for d in ds if d.unpack in MAC_PACKED and not plat.startswith("darwin-")]
        if images or any(d.unpack in MAC_PACKED for d in self.data):
            raise ValueError("a macOS disk image ('dmg') is a download for a darwin-* platform "
                             "only" + (f": {', '.join(sorted(set(images)))}" if images else ""))
        if self.node_packages:
            _inside(self.node_packages, "install.node_packages")
            if Path(self.node_packages).name != "package-lock.json":
                raise ValueError("install.node_packages names a package-lock.json")
            if self.method not in ("pip-venv", "release"):
                raise ValueError("install.node_packages is for install.method pip-venv and "
                                 "release only")
        if self.node_builds and self.method not in ("pip-venv", "release"):
            raise ValueError("install.node_builds is for install.method pip-venv and release "
                             "only")
        if self.node_lockfile:
            _inside(self.node_lockfile, "install.node_lockfile")
            if Path(self.node_lockfile).name != "package-lock.json":
                raise ValueError("install.node_lockfile names a package-lock.json")
        for d in self.data:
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
    # Its own working-copy mode where it differs from its entry's (sandbox.workspace): a
    # scanner's fix or format entry point ("rw": its change to a copy of the working copy is
    # its result) beside its read-only checks. "": its entry's.
    workspace: Literal["rw", "ro", "none", ""] = ""
    # Whether it calls the run's model, where its entry does (models.protocol): False for one
    # that never does (a converter beside the entry point that describes pictures with the
    # model, a search beside the model-assisted one), so it is given no model grant and needs no
    # model chain; None: as its entry.
    model: bool | None = None
    timeout_s: int = Field(default=3600, ge=10, le=7 * 24 * 3600)
    check: PointCheck | None = None
    # Whether it reads arbitrary public web pages itself where its entry does not (network.web
    # none): "public" for ZAP's intercepting proxy, which reaches whatever site the person's
    # own browser asks it for, or auto-editor's edit of a video its task names by its address,
    # through the run's same single way out by network.web's rules, every connection recorded;
    # a run of it that needs none of it has none (LaunchPlan.offline). On an entry point that
    # runs on a pack's host (uses), its host reads them too (agent_web). "": its entry's.
    web: Literal["", "public"] = ""
    # Whether its launch plan may expose one loopback port of its jail to this computer for its
    # run (LaunchPlan.exposed_port; its entry has sandbox.preview, or it opens a terminal of its
    # own: the preview's bridge carries it in): ZAP's proxy port, which the person points their
    # own browser at; goose's server, for their editor.
    exposes: bool = False
    # Whether it opens its project's own interactive terminal program for the person
    # (adapters/_shared/terminal.py): its page is this run's live preview, where they type in
    # it, so it works with them there and is not for a step nobody watches.
    terminal: bool = False
    # A skill pack's own entry point (argv or shim, not uses): its project's own program, started
    # by the pack's runner.py with no host agent and no model (model: false), such as the page or
    # the terminal its project gives a person at work (Slidev's live editing). How it delivers
    # each control, as the pack's own ``controls`` say how its hosts do. {} for every other.
    controls: dict[str, str] = Field(default_factory=dict)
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
    # Whether it lets the person talk to the entry from another device through a chat service
    # (goose's Telegram gateway). It is left out of the entry, with the accounts only it uses,
    # while Haskap itself is not opened from another device (harness.runtime.remote_access.offered;
    # ``near``).
    from_afar: bool = False
    # Started by Haskap when one of its entry's scheduled jobs (kept in its home) is due
    # (harness.entries.schedules), with no task, under every control of a run.
    scheduled: bool = False
    # A skill pack's entry point's own brief (a file of its adapter folder), placed before the
    # task instead of the pack's (pack.brief): one pack whose entry points each set its engine
    # up differently (godogen's targets). "": the pack's.
    brief: str = ""
    # The files input the person's Library files are when that input is not given (its
    # documents, sources, media, data: what it converts, renders, reads or analyses), as well
    # as its "library" input (harness.entries.run). "": the Library is only named in its task.
    library_as: str = ""
    # Whether it builds an app with this Mac's Xcode and installs and drives it on the person's
    # iPhone or iPad plugged in (gstack's ios-qa, ios-fix and ios-design-review): a skill pack's
    # entry point that runs only on a Mac, natively (never in the Mac's Linux VM, which has no
    # Xcode and no USB device), its jail given Haskap's Apple device grants
    # (harness.platform.macos.macos_seatbelt.APPLE_DEVICES, harness.entries.broker._apple_device_mounts)
    # and not the public web its entry reads elsewhere (a Mac jail cannot be given that).
    # Refused anywhere else and on a machine (harness.entries.support.point_refusal).
    apple_devices: bool = False

    @model_validator(mode="after")
    def _library_as(self) -> EntryPoint:
        if self.library_as:
            kinds = {i.name: i.kind for i in self.inputs}
            if LIBRARY_INPUT not in kinds or kinds.get(self.library_as) != "files":
                raise ValueError(f"library_as names a files input of an entry point that takes "
                                 f"the Library ({LIBRARY_INPUT}), not {self.library_as!r}")
        return self

    @model_validator(mode="after")
    def _one_way_to_start(self) -> EntryPoint:
        if sum(map(bool, (self.argv, self.shim, self.uses))) != 1:
            raise ValueError(f"entry point {self.id!r} needs exactly one of argv or shim "
                             "(or, for a skill pack, uses)")
        if self.apple_devices and not self.uses:
            raise ValueError(f"entry point {self.id!r}: only a skill pack's entry point drives "
                             "Apple devices (apple_devices)")
        if self.brief:
            if not self.uses:
                raise ValueError(f"entry point {self.id!r}: only a skill pack's entry point "
                                 "has a brief of its own")
            _inside(self.brief, f"entry point {self.id!r}'s brief")
        if self.controls:
            if self.uses or self.model is not False:
                raise ValueError(f"entry point {self.id!r}: only a skill pack's own entry point, "
                                 "which calls no model (model: false), has controls of its own")
            controls_checked(self.controls)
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


# The key connections a tool route or an interception may reach (the proxy serves each; "local":
# the person's local model server, on a grant for the local connection), and
# the vendor host each intercepted name stands for: its connection and the part of the path
# before the proxy's own (openrouter.ai's /api/v1/chat/completions is the proxy's
# /chat/completions on an OpenRouter grant).
TOOL_PROVIDERS = frozenset({"openrouter", "openai", "anthropic", "gemini", "kimi", "qwen",
                            "glm", "local", "antigravity"})
INTERCEPT_HOSTS: dict[str, tuple[str, str]] = {
    "openrouter.ai": ("openrouter", "/api/v1"),
    "api.openai.com": ("openai", "/v1"),
    "api.anthropic.com": ("anthropic", ""),
    "generativelanguage.googleapis.com": ("gemini", ""),
    # Google Cloud Text-to-Speech, on the Gemini API key (harness.runtime.cloud_tts).
    "texttospeech.googleapis.com": ("gemini", ""),
    "api.moonshot.ai": ("kimi", "/v1"),
    # Alibaba Cloud's DashScope (Qwen), its OpenAI-compatible mode, on the Qwen API key.
    "dashscope-intl.aliyuncs.com": ("qwen", "/compatible-mode/v1"),
    # (Its China host, for a tool that knows it alone: the key's own region is what answers.)
    "dashscope.aliyuncs.com": ("qwen", "/compatible-mode/v1"),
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
    # "antigravity" (Google's, reached only through its own CLI, so always ``plan``): answered by
    # the person's own Antigravity CLI on every connection while it is signed in (Settings,
    # Models), and not set when it is not.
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
        if self.provider == "antigravity" and not self.plan:
            raise ValueError("Antigravity answers a tool route through its own CLI only: plan")
        if self.plan and self.provider not in PLAN_FAMILY.values():
            raise ValueError(f"a tool route on a plan reaches a plan's own family "
                             f"({', '.join(sorted(PLAN_FAMILY.values()))}), not "
                             f"{self.provider!r}")
        return self


# The sign-in plans whose own client answers a tool route's calls of the plan's family
# (ToolRoute.plan), by the plan's connection kind.
PLAN_FAMILY = {"claude_sub": "anthropic", "chatgpt_sub": "openai",
               "antigravity_sub": "antigravity"}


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
                      "gemini", "none"]
    env: ModelEnv = ModelEnv()
    connections: dict[str, Route]
    # Its tools' own model calls, through the proxy on the run's grant (this module's header).
    tool_routes: tuple[ToolRoute, ...] = ()
    # Whether its own client can run the person's local model in its process, read from the
    # model's file (goose's own local inference: a task's "inference: goose" on the Local
    # connection): the models Haskap installed for the Local connection are then readable in
    # its jail, read-only. False for most.
    local_inference: bool = False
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
    "api.deepseek.com", "api.x.ai", "api.groq.com", "api.together.xyz",
    "dashscope-intl.aliyuncs.com", "dashscope.aliyuncs.com"})
# The most hosts one entry may reach besides the model proxy.
MAX_HOSTS = 32


# A server an entry runs for a service of the person's to call into (manifest network.inbound):
# where the account ``account`` is connected, it listens at the port its ``port_env`` names
# (``port`` when it names none), on this computer's loopback, or at the address the
# account's matching host variable (``port_env`` with _HOST for _PORT) names, as upstream binds
# it there. ``entry_points`` names the ones that run it (none: every one does).
class InboundPort(_Strict):
    account: str
    port_env: str
    port: int
    entry_points: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _sound(self) -> InboundPort:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,59}_PORT", self.port_env):
            raise ValueError("network.inbound's port_env is an account's ..._PORT variable")
        if isinstance(self.port, bool) or not 1024 <= self.port <= 65535:
            raise ValueError("network.inbound's port is one from 1024 to 65535")
        return self

    # The account's variable naming the address it listens at.
    @property
    def host_env(self) -> str:
        return self.port_env[:-len("_PORT")] + "_HOST"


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
    # Whether it has speech recognised through OpenRouter's speech-to-text API
    # (/audio/transcriptions: MAI-Transcribe and the like, its audio inline): through Haskap's
    # proxy on its grant (its tools find it at the proxy: its intercepted openrouter.ai), paid
    # by an OpenRouter API key whatever the run's text model is, reserved at the audio's length
    # and charged inside the run's spending limit (harness.runtime.transcription). Refused for
    # an entry that does not declare it.
    transcription: bool = False
    # Whether it makes embeddings (an OpenAI-compatible client's /embeddings): its requests go
    # through Haskap's proxy on its grant (harness.runtime.embeddings): OpenAI's own embedding
    # models paid by an OpenAI API key, reserved and charged inside the run's spending limit;
    # any other case answered by Haskap's own embedding model on this computer, which is
    # installed with the entry. Refused for an entry that does not declare it.
    embeddings: bool = False
    # The hosts the entry must reach itself (a vulnerability database, a package registry),
    # each on port 443 only, through the same single way out of its jail as the model proxy
    # (harness.entries.way_out): an allow-list of exactly these names.
    hosts: tuple[str, ...] = ()
    # Of those hosts, the ones its own programs also ask over plain HTTP (a fixed http:// address
    # in their source: Academic Research Skills' arXiv client): port 80 too, at public addresses
    # only, within the run's web limit, each connection recorded (harness.entries.way_out).
    http_hosts: tuple[str, ...] = ()
    # Whether it reads arbitrary public web pages itself ("public": a link checker, a site
    # audit, a page's own assets), through the same single way out: any public address on
    # ports 80 and 443 only, by the rules of Haskap's fetch and the browser relay (private,
    # local, loopback, link-local and metadata addresses refused, each connection, so each
    # redirect, checked on its own), within the run's web limit, every connection recorded
    # (harness.entries.way_out). "none" (the default): only its hosts.
    web: Literal["none", "public"] = "none"
    # The public-web connections one of its runs needs, when more than Haskap's usual limit
    # (harness.entries.run.WEB_LIMIT) would stop it before its work is done: AI-Scientist-v3
    # looks up a paper's references one by one. The run's limit, unless the person set one
    # (`--max-web`); at most harness.entries.run.MAX_WEB_LIMIT. None: the usual limit.
    web_connections: int | None = Field(default=None, ge=1, le=2000)
    # Whether it looks domains up with WHOIS itself (a scanner's domain-age rules), through the
    # same single way out: TCP port 43 only, to the addresses of WHOIS servers' names (a name
    # with a "whois" label: whois.iana.org, com.whois-servers.net, a registrar's whois.<name>)
    # its jail looked up through the gate, each look-up and connection recorded
    # (harness.entries.way_out). Its jail's network is then transparent (harness.runtime
    # .netjail), as a public-web entry's.
    whois: bool = False
    # Whether it checks mail addresses itself (lychee's --include-mail: it asks each address's
    # mail server whether it takes the address, as SMTP does before a message, and sends
    # none), through the same single way out: a domain's MX look-up answered by the gate's own
    # resolver, then TCP port 25 only, to the addresses of the mail servers those look-ups
    # named, each look-up and connection recorded (harness.entries.way_out). Its jail's network
    # is then transparent (harness.platform.linux.netjail), as a public-web entry's.
    mail: bool = False
    # Whether it scans a target web application the person owns ("app": a vulnerability
    # scanner, a penetration tester), through the same single way out: exactly the target
    # address the person provides and confirms, any port, private/local addresses allowed
    # (the person's own dev server), every connection recorded (harness.entries.way_out).
    # "none" (the default): no target. The target URL is taken from the run's "target" input.
    target: Literal["none", "app"] = "none"
    # The ports of this computer's loopback where its project's own local servers listen, by
    # the address its code names (VideoLingo's GPT-SoVITS API on 127.0.0.1:9880), one of which a
    # run reaches when its task picks that service (LaunchPlan.local_port), through the same
    # single way out, every connection recorded. () (the default): none.
    local_ports: tuple[int, ...] = ()
    # The person's own service hosts its accounts name, by the account variable that holds the
    # host (Hermes Agent's EMAIL_IMAP_HOST, IRC_SERVER), and the ports each may be reached on
    # (993; 6697, 6667): its way out reaches exactly those hosts on those ports (their names
    # looked up through it, each connection recorded), only where the person connected the
    # account. A variable ending in KUBECONFIG holds a Kubernetes sign-in file: each API server
    # it names, on its own port. {} (the default): none.
    account_ports: dict[str, tuple[int, ...]] = Field(default_factory=dict)
    # The same for servers of the person's own that only its sender reaches (its adapter's sender.py,
    # harness.entries.senders), once the person has said yes to what is sent there: Docling's
    # Docling Serve (DOCLING_SERVICE_URL). A run's jail never does. {} (the default): none.
    sender_account_ports: dict[str, tuple[int, ...]] = Field(default_factory=dict)
    # The servers it runs for the person's own services to call into (Hermes Agent's webhook
    # platforms: BlueBubbles posts each iMessage to its webhook, LINE, Teams and WhatsApp Cloud
    # to theirs), each where one of its accounts is connected: listened for on this computer
    # at the port the account names (or the default upstream gives) and carried into the jail,
    # to its server on its own loopback there (harness.entries.inbound). () (the default): none.
    inbound: tuple[InboundPort, ...] = ()
    # Hosts only its sender reaches (its adapter's sender.py, harness.entries.senders), and the
    # TCP ports it reaches them on, when they are not on 443: where VHS's `vhs publish` uploads
    # a recording by SSH, on the person's yes, from a jail of its own. A run's jail never does.
    # {} (the default): none.
    sender_ports: dict[str, tuple[int, ...]] = Field(default_factory=dict)
    # Whether it reaches hosts named by the run's own inputs (the remote MCP servers the person
    # or the plan gives GPT Researcher: its adapter's LaunchPlan.hosts), through the same single
    # way out: exactly those hosts, each on port 443 only, never a model provider's, recorded
    # with the run (adapter_control hosts_allowed) and each connection counted
    # (harness.entries.run). False (the default): only its own hosts.
    input_hosts: bool = False
    # Hosts it reaches only when the person asks for them in the run's task (a "remote tests:
    # on" line, harness.entries.run.REMOTE_ASKED: promptfoo MCP's remote test data, which its
    # evaluations name only as they run), with input_hosts, for that run alone, recorded:
    # {"": hosts any such run reaches, <account id of its manifest>: hosts reached only while
    # that account is connected, a host being "{VARIABLE}" too: the one that account's setting
    # names (a site's address, SHAREPOINT_BASE_URL; a connection string's Blob service host,
    # AZURE_STORAGE_CONNECTION_STRING: harness.entries.run._account_host), or one of the host
    # patterns Haskap vetted for a service whose host only what it reads names as it runs
    # (way_out.REQUEST_PATTERNS: an Azure blob's storage account, *.blob.core.windows.net)};
    # a host's patterns (way_out.INPUT_PATTERNS) beside it. {} (the default): none.
    on_request: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    @field_validator("on_request")
    @classmethod
    def _on_request(cls, v: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        from harness.entries.way_out import REQUEST_PATTERNS

        bad = [h for k, hosts in v.items() for h in hosts
               if not (k and re.fullmatch(r"\{[A-Z][A-Z0-9_]{0,63}\}", h))
               and h not in REQUEST_PATTERNS
               and (not _HOST.match(h) or h in MODEL_HOSTS)]
        if bad:
            raise ValueError(f"network.on_request names plain hosts, never a model "
                             f"provider's: {bad}")
        return v

    # Returns: ``v`` when every entry is a plain, distinct host name that is not a model
    #   provider's. Errors: ValueError naming the problem.
    # Returns: ``v`` when each variable is one an account may set and each port a TCP port
    #   other than DNS's. Errors: ValueError.
    @field_validator("account_ports", "sender_account_ports")
    @classmethod
    def _account_ports(cls, v: dict[str, tuple[int, ...]]) -> dict[str, tuple[int, ...]]:
        for name, ports in v.items():
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) or not ports \
                    or any(isinstance(p, bool) or not 1 <= p <= 65535 or p == 53 for p in ports):
                raise ValueError("network.account_ports and sender_account_ports map an account's "
                                 "host variable to the TCP ports (not 53) it may be reached on")
        return v

    # Returns: ``v`` when each is a public host's name with TCP ports. Errors: ValueError.
    @field_validator("sender_ports")
    @classmethod
    def _sender_ports(cls, v: dict[str, tuple[int, ...]]) -> dict[str, tuple[int, ...]]:
        for host, ports in v.items():
            if not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host) or not ports \
                    or any(isinstance(p, bool) or not 1 <= p <= 65535 or p == 53 for p in ports):
                raise ValueError("network.sender_ports maps a host's name to the TCP ports "
                                 "(not 53) its sender reaches it on")
        return v

    # Returns: ``v`` when every port is a distinct unprivileged one. Errors: ValueError.
    @field_validator("local_ports")
    @classmethod
    def _local_ports(cls, v: tuple[int, ...]) -> tuple[int, ...]:
        if any(isinstance(p, bool) or not 1024 <= p <= 65535 for p in v) or len(set(v)) != len(v):
            raise ValueError("network.local_ports are distinct ports from 1024 to 65535")
        return v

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
    # Where its project publishes no build for a platform: the lock of the image Haskap
    # assembles there in its place ({platform: lock file, relative to Haskap's own folder}: a
    # pinned Debian base image and Debian's packages at one snapshot, harness.runtime.deb_image),
    # kept under this image's digest, so the entry's tools run on it unchanged.
    assembled: dict[Literal["linux-arm64", "linux-x64"], str] = {}

    # Returns: ``v`` when each lock is a JSON file under adapters/. Errors: ValueError.
    @field_validator("assembled")
    @classmethod
    def _assembled(cls, v: dict) -> dict:
        for path in v.values():
            parts = posixpath.normpath(path).split("/")
            if path.startswith("/") or ".." in path.split("/") or parts[:1] != ["adapters"] \
                    or not path.endswith(".json"):
                raise ValueError("sandbox image assembled locks are JSON files under adapters/")
        return v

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


class Appliance(_Strict):
    # An entry's appliance (sandbox.needs "machine-appliance"): a multi-container application its
    # launcher brings up and drives on a machine's OWN container daemon (real rootful Docker, which
    # gives each container its own user), rather than on Haskap's single-UID daemon here. For an
    # upstream project whose containers run as several non-root users (a database that drops to its
    # own user, workers that run as an unprivileged uid), which Haskap's one-UID daemon cannot give.
    # The machine (a disposable instance Haskap places it on, harness.machines) is the sandbox
    # boundary; Haskap binds that machine's daemon socket into the entry's jail there and pulls and
    # verifies every image named here, by digest, on it before the launcher runs — the launcher
    # brings up nothing this does not name.
    images: tuple[Image, ...]
    # Optional images the launcher brings up only for a run that asks for them (ARTEX's Ghidra
    # reverse-engineering sidecar, its `test-binaries` entry point): off in the upstream project's
    # default deployment and here, so the machine's agent does not pull them with ``images`` on
    # every run -- the launcher pulls one by digest on the machine's own Docker when the run enables
    # it. Recorded here so every image the appliance can run is pinned and audited, as ``images``
    # are.
    optional_images: tuple[Image, ...] = ()
    # Whether its containers reach the hosts network.hosts names (and a confirmed target app)
    # through the run's one way out, so Haskap sees and limits what they reach; False: no way out.
    egress: bool = False

    @model_validator(mode="after")
    def _sound(self) -> Appliance:
        refs = [i.ref for i in self.images]
        if not refs or len(set(refs)) != len(refs):
            raise ValueError("sandbox.appliance.images names each pinned image once")
        opt = [i.ref for i in self.optional_images]
        if len(set(opt)) != len(opt) or set(opt) & set(refs):
            raise ValueError("sandbox.appliance.optional_images names each extra pinned image "
                             "once, none already in images")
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
    # "machine-appliance", a multi-container application its launcher brings up and drives on a
    # machine's own real Docker (``appliance``; harness.entries.remote): for an upstream project
    # whose containers run as several non-root users, which Haskap's single-UID daemon cannot give.
    needs: tuple[Literal["display", "container", "gpu", "container-engine", "container-daemon",
                         "browser", "service-stack", "machine-appliance"], ...] = ()
    # What its sandbox is given where this computer can give it, and its run goes on without
    # where it cannot (a pack whose few skills run containers: Scientific Skills' QIIME 2 and
    # CellProfiler; a testing tool whose browsers may also be shown: Playwright Test): the
    # container daemon and a virtual display so far. Never refuses a run or a connection.
    optional_needs: tuple[Literal["container-daemon", "display"], ...] = ()
    # Its needs on a platform it names (install.platform_key), in place of ``needs`` there: an
    # entry that starts containers on Linux and runs natively on pinned builds of its own on
    # Windows (OWASP ZAP: its Docker image on Linux, its own release on a pinned Java on
    # Windows, from install.extra) names that platform with what it needs there ([] for
    # nothing). Read when the manifest is read on that platform (``_here``), so every check of
    # its needs (support, the broker, installing) sees this computer's; the engine images go
    # with the container engine where that need is left out.
    platform_needs: dict[str, tuple[Literal["display", "container", "gpu", "container-engine",
                                            "container-daemon", "browser", "service-stack"],
                                    ...]] = Field(default_factory=dict)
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
    # Windows only: its programs make named pipes by names of their own (a terminal's, those a
    # runtime makes for what it starts), which a Windows sandbox refuses outside
    # \\.\pipe\LOCAL\: each such name is then the sandbox's own pipe of that name, for every
    # program of its jail, and no program is changed (harness.platform.windows.windows_sandbox
    # .new_pipe_names). For a skill pack, its host's run. Other systems ignore it.
    windows_pipes: bool = False
    # Windows only: its programs list every folder above where they run (esbuild, as each Vite
    # build does, looking for node_modules and package.json), which a Windows sandbox lets
    # them look at but not list: each such folder is then listed as an empty one, as on
    # Linux the folders above a jail's mounts hold nothing but the way down, and no program
    # is changed (harness.platform.windows.windows_jail WinJail.lists_above). For a skill pack, its
    # host's run. Other systems ignore it.
    windows_lists_above: bool = False
    # Windows only: its programs include MSYS2's (a pack's pinned bash, for hook scripts
    # BusyBox's shell cannot run), whose runtime makes the folders of its named objects and its
    # pipes by names a Windows sandbox refuses: each is then made the sandbox's own, and no
    # program is changed (harness.platform.windows.windows_msys_names). For a skill pack, its host's run.
    # Other systems ignore it.
    windows_msys: bool = False
    # Windows only: its programs reach the public web themselves and take no proxy setting
    # (SteamCMD: its own update downloads and its Steam connections), which a Windows sandbox,
    # whose only way out is Haskap's proxy, would leave with no network at all: their name
    # look-ups and their connections to ports 80 and 443 are carried to the way out's gate by the
    # launch's debugger (harness.platform.windows.windows_mail_calls), as a Linux jail's transparent way
    # out carries them, and the gate decides on each by its rules for the public web (network.web:
    # public, which it needs) and records it. For a skill pack, its host's run. Other systems
    # ignore it.
    windows_web_calls: bool = False
    # The host agents an orchestrator drives in a terminal (interactively, in tmux panes:
    # adapters/_shared/host_agents.py ``interactive``). "codex": Codex's terminal, which
    # runs only with Haskap's checked shell as the jail's login shell (LaunchPlan
    # .login_shell), here and on a machine;
    # "gemini-cli", "opencode", "pi": their terminals, every shell command (their "!" modes'
    # too) checked by Haskap's hook, plugin or extension, or the terminal's checked shell;
    # "copilot-cli", "kimi-cli": their terminals, their shell modes through the checked shell.
    terminal_agents: tuple[Literal["claude-code", "codex", "gemini-cli", "opencode", "pi",
                                   "copilot-cli", "kimi-cli"], ...] = ()
    # The pinned image of an entry that needs a container; only with that need.
    image: Image | None = None
    # The images an entry that starts containers of its own (sandbox.needs
    # "container-engine") may run, each pinned by digest: Haskap serves the entry a
    # Docker-compatible socket (harness.runtime.container_engine) that starts only these, as
    # Haskap's own container sandboxes. Only with that need.
    engine_images: tuple[Image, ...] = ()
    # A skill pack's service stack (sandbox.needs "service-stack"); only with that need.
    stack: ServiceStack | None = None
    # An entry's appliance on a machine's own Docker (sandbox.needs "machine-appliance"); only
    # with that need.
    appliance: Appliance | None = None

    # Returns: ``data`` with this platform's needs (``platform_needs``) as its ``needs``, and no
    #   engine images where the container engine is not among them; unchanged elsewhere.
    @model_validator(mode="before")
    @classmethod
    def _here(cls, data):
        if not isinstance(data, dict) or not data.get("platform_needs"):
            return data
        unknown = [p for p in data["platform_needs"] if p not in PLATFORMS]
        if unknown:
            raise ValueError(f"sandbox.platform_needs names unknown platforms {unknown}")
        here = _platform_key()
        if here not in data["platform_needs"]:
            return data
        out = dict(data, needs=list(data["platform_needs"][here] or ()))
        if "container-engine" not in out["needs"]:
            out.pop("engine_images", None)
        return out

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
        if ("machine-appliance" in self.needs) != (self.appliance is not None):
            raise ValueError("an entry that needs a machine appliance names its "
                             "sandbox.appliance, and only such an entry does")
        if "machine-appliance" in self.needs and ({"container", "container-engine",
                                                   "container-daemon", "service-stack"}
                                                  & set(self.needs)):
            raise ValueError("an entry that runs an appliance on a machine's own Docker has no "
                             "other container need")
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
# The host agents an orchestrator may start (its manifest's ``agents``: adapters/_shared/
# host_agents.py wraps each in its own adapter's controls): the pack hosts, pi and goose
# (goose in a jail of its own, its commands checked at exec there).
ORCHESTRATOR_AGENTS = (*PACK_HOSTS, "pi", "goose", "gemini-cli", "qwen-code", "aider",
                       "copilot-cli", "kimi-cli", "roo-cli")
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
    # The listed entry whose pinned source ``path`` is in, when not this pack's own ("" for
    #   its own): one of its pack.companions, whose skill it offers unmodified at that entry's
    #   pin and under its licence (Scientific Writer's docx, pdf, pptx and xlsx, which its
    #   upstream bundles, from Anthropic Skills, which publishes them under Apache-2.0),
    #   offered in a run where that companion is installed, its programs given with it
    #   (harness.entries.packs.skill_root).
    source: str = ""
    # The part of its entry under a licence that is not free whose source ``path`` is in, when
    #   not the entry's own ("" for its own): one of its manifest's ``nonfree_parts``
    #   (NonFreePart), kept apart in nonfree_upstream/<entry id>/<part> (Scientific Skills'
    #   rowan, what-if-oracle and deepspot-m).
    part: str = ""
    # The platforms it is offered on (PLATFORMS), when not every platform its entry runs on: a
    #   skill whose packages, programs or images are published or built for those alone
    #   (Scientific Skills' deeptools, whose pyBigWig has no Linux arm64 wheel). Elsewhere its
    #   entry installs and runs without it, and its page says so
    #   (harness.entries.packs.offered_here, platform_skills). () for every platform.
    platforms: tuple[str, ...] = ()

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", v):
            raise ValueError(f"skill name {v!r} must be lower-case letters, digits and dashes")
        return v

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(v)) != len(v) or any(p not in PLATFORMS for p in v):
            raise ValueError(f"a skill's platforms must name platforms once each from "
                             f"{', '.join(PLATFORMS)}: {v}")
        return v

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if not v or _escapes(v):
            raise ValueError(f"a skill's path must be a folder inside the pack's source: {v!r}")
        return v


# A part of a free entry's project under a licence that is not free (Scientific Skills' rowan
# skill, under Rowan's terms; what-if-oracle, CC BY-NC-SA 4.0; deepspot-m, PolyForm
# Noncommercial): one entry for one project, its part's source kept apart as Debian keeps its
# non-free area, in nonfree_upstream/<entry id>/<part> (part_path) with its own pinned record at
# the entry's commit, its licence and terms; its skills read from there (PackSkill.part). The
# entry's area is its own licence's (harness.entries.areas.area); each part shows its own licence
# on the entry's card and page and is asked about before a plan uses it, as a non-free entry is
# (harness.entries.areas.part, harness.haskap_agents.planner.licence_question).
class NonFreePart(_Strict):
    licence: str
    # Its licence files, in its source folder (as upstream.licence_files are in the entry's).
    licence_files: tuple[str, ...]
    authors: str = ""

    @field_validator("licence")
    @classmethod
    def _not_free(cls, v: str) -> str:
        from harness.entries import areas

        if areas.is_free(v):
            raise ValueError(f"a non-free part's licence is not free; {v} is (its source is the "
                             "entry's own)")
        return v


# A command name a pack's tool is called by on its host's PATH ("godot", "blender",
# "clang++", and a vendor's own capitalised name its instructions use: "UnrealEditor-Cmd").
_TOOL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")


# A remote MCP server a pack gives its host (Knowledge Work's connectors: Snowflake,
# BigQuery, Atlassian...), on the person's own account with the service (``account``,
# harness.entries.accounts), connected in the entry's Setup. Its address is ``url``, or the
# account's ``url_env`` field when each person's server has an address of their own (a
# Snowflake account's, a Databricks workspace's). The host sends the account's ``token_env``
# field in the ``header`` it names (``scheme`` before it: "Bearer"), read by the host from its
# own environment, so the token is never written into a file or a command line. The server's
# host is reached through the run's one way out, on port 443 only, each connection recorded.
# It is given only when its account is connected; all of its tools are offered.
class PackRemoteMcp(_Strict):
    account: str
    url: str = ""
    url_env: str = ""
    token_env: str
    header: str = "Authorization"
    scheme: str = "Bearer"
    # The server works without the account too (its free access, BGPT's): given on every run,
    # its header added only when the person connected the account.
    token_optional: bool = False
    # HTTP Basic authentication (DataForSEO's): the account's login field; ``token_env`` is
    # then its password field, and the host is given "Basic <base64(login:password)>", made by
    # Haskap for the run under basic_auth_env(token_env) (harness.entries.accounts.env_for).
    basic_user_env: str = ""

    @model_validator(mode="after")
    def _sound(self) -> PackRemoteMcp:
        if bool(self.url) == bool(self.url_env):
            raise ValueError("a remote MCP server names its url or its account's url_env, "
                             "one of them")
        if self.url and not self.url.startswith("https://"):
            raise ValueError("a remote MCP server's url is https://")
        for v in (self.url_env, self.token_env, self.basic_user_env):
            if v and not _ENV_NAME.match(v):
                raise ValueError(f"{v!r} is not a variable name")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,63}", self.header):
            raise ValueError("a remote MCP server's header is a header name")
        if self.scheme and not re.fullmatch(r"[A-Za-z]{1,32}", self.scheme):
            raise ValueError("a remote MCP server's scheme is one word (Bearer)")
        if self.token_optional and not self.url:
            raise ValueError("a remote MCP server given without its account names its url")
        if self.basic_user_env and (self.scheme.lower() != "basic"
                                    or self.header.lower() != "authorization"):
            raise ValueError("a remote MCP server with basic_user_env sends Authorization: Basic")
        return self


# Returns: The variable a remote MCP server's Basic credentials are given in, from its password
#   field's name.
def basic_auth_env(token_env: str) -> str:
    return f"{token_env}_BASIC_AUTH"


# What of a pack's MCP server needs one of its accounts (PackMcp.by_account).
class PackMcpAccount(_Strict):
    tools: tuple[str, ...] = ()
    unset: tuple[str, ...] = ()


# An MCP server a pack gives its host (MCP for Blender's), served over stdio by a program of
# the pack's installation inside the host's jail. In ``args`` and ``env``, "{install}",
# "{source}" and "{adapter}" are the pack's installation, pinned source and adapter folder;
# "{adapter_url}" that folder as a file: URL (what Node's --import takes on every platform: on
# Windows it reads "C:\..." as a URL of scheme "c:"). In ``env``, "{theme}" is the colours of the
# theme the person uses in Haskap as JSON (harness.record.theme), "{}" when none was told: for a
# server whose pictures are drawn in it.
class PackMcp(_Strict):
    # The program, a path in the pack's installation ("venv/bin/python").
    command: str
    # Its program on a platform where it is elsewhere in the installation, by platform
    #   ({windows-x64: node/node.exe}: nodejs.org's Windows zips keep node.exe at the top).
    platform_commands: dict[str, str] = Field(default_factory=dict)
    args: tuple[str, ...] = ()
    env: dict[str, str] = Field(default_factory=dict)
    # The only tools of it the host may call (each allowed by name; the rest are refused).
    tools: tuple[str, ...]
    # Its tools that run code, by the argument holding the code: Haskap's command check sees
    #   each call before it runs, as it sees a shell command (the host's pre-tool hook).
    code_tools: dict[str, str] = Field(default_factory=dict)
    # The language of that code, which the check is shown it as: Python (`python3 -c ...`,
    #   MCP for Blender's scripts), GDScript (a script Godot runs, Godot AI's) or JavaScript
    #   (`node -e ...`, Playwright's).
    code_language: Literal["python", "gdscript", "javascript"] = "python"
    # The argument of a JavaScript ``code_tools`` tool that names a file whose code it runs instead
    #   (Playwright's "filename"): the check is shown that file (`node -- <file>`).
    code_files: dict[str, str] = Field(default_factory=dict)
    # Its tools the host may call only with these ops (the call's "op" argument, as a
    #   `<domain>_manage` tool takes it): {tool: its ops}. Any other op is refused by the
    #   host's pre-tool check before it runs (a read-only status alone, say).
    ops: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # What of it needs one of the pack's accounts (promptfoo Cloud's sharing and remote
    #   generation): {account: its tools the host may call too, and the variables of ``env``
    #   left out}, both only when the person connected that account
    #   (harness.entries.packs.mcp_servers). The account's own variables reach the server
    #   from its host's environment, as every account of the pack's do.
    by_account: dict[str, PackMcpAccount] = Field(default_factory=dict)
    # The pack's account the whole server works on (Ahrefs' and Firecrawl's own): it is given to
    #   the host only when the person connected that account, as an extension's installer adds
    #   its server only with a key. "": it is always given.
    account: str = ""
    # Whether a tool of it waits for the person's answer to what Haskap asks them for it (its
    #   adapter's sender on this computer: harness.entries.senders, browser-use's
    #   browser_feedback): the server is given the run's ask socket (HASKAP_ASK_SOCKET) and its
    #   host lets one call take as long as a question waits (packs.mcp_servers).
    asks: bool = False

    @model_validator(mode="after")
    def _sound(self) -> PackMcp:
        _inside(self.command, "pack.mcp command")
        for plat, command in self.platform_commands.items():
            if plat not in PLATFORMS:
                raise ValueError(f"pack.mcp platform_commands names {plat!r}, not a platform")
            _inside(command, f"pack.mcp platform_commands {plat}")
        if not self.tools or len(set(self.tools)) != len(self.tools):
            raise ValueError("pack.mcp names the tools its host may call, each once")
        more = [t for a in self.by_account.values() for t in a.tools]
        bad = [t for t in (*self.tools, *self.code_tools, *more)
               if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", t)]
        if bad:
            raise ValueError(f"pack.mcp tools {bad} are not tool names")
        stray = [t for t in self.code_tools if t not in self.tools]
        if stray:
            raise ValueError(f"pack.mcp code_tools {stray} are not among its tools")
        if self.code_files and (self.code_language != "javascript"
                                or not set(self.code_files) <= set(self.code_tools)):
            raise ValueError("pack.mcp code_files are JavaScript code_tools' own")
        stray = [t for t in self.ops if t not in self.tools]
        if stray:
            raise ValueError(f"pack.mcp ops {stray} are not among its tools")
        if any(not ops or len(set(ops)) != len(ops)
               or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", o) for o in ops)
               for ops in self.ops.values()):
            raise ValueError("pack.mcp ops names each tool's ops, each once")
        if len(set(more)) != len(more) or set(more) & set(self.tools):
            raise ValueError("pack.mcp by_account names tools beside its tools, each once")
        unset = [v for a in self.by_account.values() for v in a.unset if v not in self.env]
        if unset:
            raise ValueError(f"pack.mcp by_account unsets {unset}, which its env does not set")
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


# A writable copy of a folder of a pack's installation that its host's tools run from, kept
# across its runs in Haskap's data (harness.entries.packs.prepare_checkout): for a tool
# collection whose launchers find their environments and write their caches inside their own
# checkout (godogen_assets' bin/*, each running <part>/.venv/bin/python, qwen-image's
# quantized model in image/models/). Copied again from the installation only when the pinned
# source changes (what a tool or the host wrote there stays), bound read-write in its host's
# jail at its own path on this computer only, and named to the host by ``env``.
class PackCheckout(_Strict):
    # Its folder's name.
    name: str
    # The installation's folder it is a copy of (a download's ``to``); with ``optional``, that
    #   optional data set's folder.
    source: str
    # The optional data set (install.optional_data) holding ``source``, when it is not the
    #   installation's own: a collection the person accepts before it is fetched (godogen_assets,
    #   which has no licence). The checkout is made only once that set is here, and the pack's
    #   other sets laid out in it (``hub``, ``data``) are fetched only then; "" for the
    #   installation's.
    optional: str = ""
    # The variable naming its path to the host ("GODOGEN_ASSETS").
    env: str
    # More variables naming the same path, for its other tools' own settings (gstack's state
    #   kept by gstack as GSTACK_STATE_ROOT and gbrain's as GBRAIN_HOME).
    env_also: tuple[str, ...] = ()
    # Folders in the copy where folders of the installation are bound read-only, each when the
    #   installation has it (an environment installed only on a computer with an NVIDIA GPU:
    #   "image/.venv": "envs/assets-image"), by the path in the copy; an empty folder otherwise.
    links: dict[str, str] = Field(default_factory=dict)
    # Folders of the copy first on its host's PATH (its launchers: "bin").
    path: tuple[str, ...] = ()
    # A folder in the copy made the Hugging Face Hub's cache (HF_HUB_CACHE, offline) of the
    #   pack's optional data sets that are Hub snapshots (optional_data hub) and are here.
    hub: str = ""
    # Optional data sets laid out in the copy as its setup downloads them into a folder
    #   (`hf download --local-dir`, a release unpacked into deps/), by the folder in the copy:
    #   each file of the set (its ``to``) a link at <folder>/<to> to the set's own (bound
    #   read-only at its own path), made anew each time, over the copy's own file there; none
    #   for a set that is not here ({"rig/Make-It-Animatable": "make-it-animatable"}).
    data: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _paths(self) -> PackCheckout:
        for where in self.data:
            _inside(where, "a pack.checkout data folder")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", self.name):
            raise ValueError("pack.checkout.name must be a plain folder name")
        for name in (self.env, *self.env_also):
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) \
                    or name.startswith(_PACK_ENV_REFUSED_PREFIXES) or name in _PACK_ENV_REFUSED:
                raise ValueError(f"pack.checkout.env may not be {name!r}")
        _inside(self.source, "pack.checkout source")
        for where, what in self.links.items():
            _inside(where, "a pack.checkout link")
            _inside(what, "a pack.checkout link's folder")
        for where in (*self.path, *((self.hub,) if self.hub else ())):
            _inside(where, "a pack.checkout folder")
        return self


# What a pack's env may never set: Haskap's own, where programs and libraries are found, a way
# out, a key, a token, a model's address.
_PACK_ENV_REFUSED = frozenset({"PATH", "HOME", "TMPDIR", "SHELL", "USER", "LOGNAME", "PWD",
                               "BASH_ENV", "ENV", "DISPLAY", "XAUTHORITY", "NODE_OPTIONS"})
_PACK_ENV_REFUSED_PREFIXES = ("HASKAP_", "LD_", "PYTHON", "CLAUDE", "CODEX", "ANTHROPIC",
                              "OPENAI", "XDG_", "GIT_", "SSL_", "NO_PROXY")
_PACK_ENV_REFUSED_SUFFIXES = ("_PROXY", "_KEY", "_TOKEN", "_SECRET", "_BASE_URL", "_URL",
                              "_HOST", "_PATH")
# Whose commits a pack's git makes, where it pushes them with the person's account: the person's
# (harness.github.person), which the broker puts in place of these, for git's own variables alone.
PACK_PERSON = {"GIT_AUTHOR_NAME": "{person:name}", "GIT_AUTHOR_EMAIL": "{person:email}",
               "GIT_COMMITTER_NAME": "{person:name}", "GIT_COMMITTER_EMAIL": "{person:email}"}
# The one kind of path a pack's env may set: where a tool finds what the pack pinned in its own
# read-only installation (its value "{install}/..."), never a folder elsewhere and never a
# search path for programs or libraries: Playwright's browsers folder (the pinned browser
# build it starts, unpacked there); Godot's Android export's debug keystore (the one the
# Android SDK entry makes when it is installed); EasyOCR's models folder (the pinned detector and
# recognition models it loads instead of downloading them); the pinned Chrome and ChromeDriver
# that @axe-core/cli (CHROME_TEST_PATH, CHROMEDRIVER_TEST_PATH) and Puppeteer
# (PUPPETEER_EXECUTABLE_PATH) start instead of downloading their own; gstack's browser's
# Chrome (GSTACK_CHROMIUM_PATH: its wrapper of the pinned Chrome builds); Docling's models folder;
# the pinned LibreOffice Marp starts; the pinned browser Kaleido draws Plotly's pictures in
# (BROWSER_PATH); GraphicsMagick's own settings folder, for GNU Octave's pictures.
_PACK_ENV_INSTALL_PATHS = frozenset({"PLAYWRIGHT_BROWSERS_PATH",
                                     "GODOT_ANDROID_KEYSTORE_DEBUG_PATH",
                                     "EASYOCR_MODULE_PATH", "CHROME_TEST_PATH",
                                     "CHROMEDRIVER_TEST_PATH", "PUPPETEER_EXECUTABLE_PATH",
                                     "GSTACK_CHROMIUM_PATH", "DOCLING_ARTIFACTS_PATH",
                                     "SOFFICE_PATH", "BROWSER_PATH", "MAGICK_CONFIGURE_PATH"})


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
# (${CLAUDE_PLUGIN_ROOT}/<name>). Its hooks run on Codex and OpenCode too, each event put in Claude
# Code's words (adapters/_shared/skills.plugin_hooks, injail/plugin_hooks.py). Its agents are
# Claude Code's alone unless ``everywhere``: elsewhere their roles run as the host's own
# sub-agents from the skills' prompts. Each agent may only narrow what Claude Code allows (its tools); each hook is a
# command of the pinned source, run beside Haskap's own hooks, never instead of them
# (harness.entries.packs.problems checks both).
# With ``everywhere`` its agents are part of how the pack works, so every host is given them:
# Codex as agent roles and OpenCode as sub-agents, as a pack of several plugins' agents are
# (harness.entries.packs.role_sets). Such an agent may name any model (every one runs on the
# run's) and have the front matter a project's own agents have (packs.PROJECT_AGENT_KEYS).
class PackPlugin(_Strict):
    # Its agents folder in the source: Markdown files, one agent each.
    agents: str = ""
    # More agents of its own kept elsewhere in the source, one Markdown file each, given with
    #   those of its agents folder under their files' names (an extension's own agent, which its
    #   installer copies beside them: claude-seo's extensions/matomo/agents/seo-matomo.md).
    #   Alone, for a source whose agents are files among others of a folder (Playwright's).
    more_agents: tuple[str, ...] = ()
    # What each word its agents' ``tools`` are named by, that is not a tool of Claude Code's, is
    #   there, for agents written once for every coding agent (Playwright's "search" and "edit",
    #   which its own installer puts in each one's words): with it, a tool named
    #   "<MCP server>/<tool>" is that tool of the pack's own server (pack.mcp). Each host is given
    #   the agents with their tools so named (harness.entries.packs.agent_tools).
    agent_tools: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # Its slash commands folder in the source: Markdown files, one command each.
    commands: str = ""
    # Its hooks folder in the source, holding hooks.json.
    hooks: str = ""
    # A project settings file of the source (.claude/settings.json) whose "hooks" are its hooks
    #   instead of a hooks.json: each "$CLAUDE_PROJECT_DIR/<the hooks folder>/" it names (or, in
    #   an example the person fills in, "/ABSOLUTE/PATH/<a folder>/<the hooks folder>/") is the
    #   plugin's hooks folder (${CLAUDE_PLUGIN_ROOT}/hooks/), so they run its shipped scripts as
    #   a plugin's do, each checked first. "": its hooks folder's hooks.json.
    hooks_settings: str = ""
    # More of its hooks folder's scripts to run, by event ({"SessionStart": [handoff-read.sh]}),
    #   which its documents name for events its settings file leaves to the person.
    more_hooks: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # Other folders of the source its hooks run programs from, each found by its folder name
    #   at the plugin's root.
    folders: tuple[str, ...] = ()
    # Whether its agents and commands are given on every host it runs on, not on Claude Code
    #   alone (its hooks are given on every host either way).
    everywhere: bool = False

    @model_validator(mode="after")
    def _paths(self) -> PackPlugin:
        agents = self.agents or self.more_agents
        if not agents and not self.hooks and not self.commands:
            raise ValueError("pack.plugin names its agents, commands or hooks folder")
        if self.everywhere and not (agents or self.commands):
            raise ValueError("pack.plugin everywhere gives its agents and commands: name a folder")
        if self.more_hooks and not self.hooks:
            raise ValueError("pack.plugin more_hooks are scripts of its hooks folder (hooks)")
        for p in (self.agents, self.commands, self.hooks, *self.folders, *self.more_agents,
                  *(f for scripts in self.more_hooks.values() for f in scripts)):
            if p:
                _inside(p, "a pack.plugin folder")
        if self.agent_tools and not agents:
            raise ValueError("pack.plugin agent_tools are its agents' words: name its agents")
        names = [Path(f).name for f in self.folders]
        if len(set(names)) != len(names) or set(names) & {"agents", "hooks", "skills",
                                                          "commands", ".claude-plugin"}:
            raise ValueError("pack.plugin folders are found by their names, each once, never "
                             "one Claude Code reads a plugin's parts from")
        if self.folders and not self.hooks:
            raise ValueError("pack.plugin folders are what its hooks run: name its hooks")
        if self.hooks_settings and not self.hooks:
            raise ValueError("pack.plugin hooks_settings needs its hooks folder (hooks)")
        return self


# A program the person installed themselves that its runs use and Haskap cannot ship (Unity's
# editors, an Unreal Engine installation): the folder the person names in the entry's Setup, the
# plain field ``field`` of its account ``account`` (one of its manifest's ``accounts``, never a
# secret one), given to its host's jail read-only at that same path, after it is checked to be a
# real folder (no link on its path), none of Haskap's own or of the folders of secrets, holding a
# file one of ``marks`` matches (globs under the folder: "*/Editor/Unity" for Unity Hub's
# editors folder); its ``bin`` folders (relative) first on PATH and the folder under ``field``'s
# variable (harness.entries.own_programs, harness.entries.broker). Not saved: left out, and its
# skills say what works without it.
class PackOwnProgram(_Strict):
    # The program as the person reads it ("Unity editors").
    name: str
    account: str
    field: str
    marks: tuple[str, ...]
    bin: tuple[str, ...] = ()
    # Folders in it where the program itself writes as it runs (a source-built Unreal Engine's
    #   Engine/Saved, Engine/Intermediate and Engine/DerivedDataCache), bound read-write over
    #   the read-only folder where they are there, each checked as the folder is.
    writes: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _sound(self) -> PackOwnProgram:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", self.field) \
                or self.field in _PACK_ENV_REFUSED \
                or self.field.startswith(_PACK_ENV_REFUSED_PREFIXES):
            raise ValueError(f"pack.own_programs {self.name}: {self.field!r} is not a variable "
                             "a pack may set")
        if not self.marks:
            raise ValueError(f"pack.own_programs {self.name} names the file that shows the "
                             "folder holds it (marks)")
        for rel in (*self.marks, *self.bin, *self.writes):
            _inside(rel, f"pack.own_programs {self.name}")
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
    # Whether the pack cannot do its work without it (a vendor's editor that needs its licence,
    #   or a tool that signs in as the person's own account): a plan or run that uses it waits
    #   until the person signed in. False: optional, ``adds`` says what signing in adds.
    required: bool = False
    # What signing in adds, for an optional account ("signing in keeps your critiques and
    #   audits"); "" for a required one.
    adds: str = ""
    # The vendor (as the page says "Sign in to <vendor>"): "Impeccable".
    vendor: str = ""
    # How its sign-in shows: "window" (the vendor’s own window, opened on the person’s screen)
    #   or "terminal" (its questions in a guided terminal on the page: Impeccable).
    signin_how: Literal["window", "terminal"] = "terminal"
    env: dict[str, str] = Field(default_factory=dict)
    # Folders under a home where the vendor's own tools keep their sign-in, activation or
    #   licence, for tools that have no setting to keep it elsewhere: each is kept in the
    #   account folder    #   as home/<the same path> and bound read-write at that path in its host's jail home.
    #   The person's own sign-in command, run in their terminal, is given that folder as its
    #   home ("HOME={account}/home ..."), so it writes there.
    home: tuple[str, ...] = ()
    # Those folders on a platform where the vendor's tools keep them elsewhere under a home, in
    #   place of ``home`` there ({windows-x64: [AppData/Roaming/UnityHub]}); its programs are
    #   told that AppData is the home's own (harness.entries.vendor_signins.home_env).
    platform_home: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # The sign-in and sign-out commands, as words for the person's terminal: "{account}" is
    #   the folder, "{install}" the pack's installation.
    signin: str
    signout: str = ""
    # A glob in the folder for the vendor's signed-in marker, and its key; with no key, the
    #   marker's being there is the sign-in (a vendor whose marker is not JSON, such as a
    #   licence file; Haskap never reads it).
    state_file: str
    state_key: str = "signed_in"
    # Further globs in the folder whose file's being there is a sign-in too, never read: a
    #   licence activated without the vendor's sign-in (Unity's serial: its Unity_lic.ulf).
    state_also: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _sound(self) -> PackAccount:
        bad = [k for k in self.env if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k)
               or k in _PACK_ENV_REFUSED or k.startswith(_PACK_ENV_REFUSED_PREFIXES)]
        if bad or not (self.env or self.home):
            raise ValueError(f"pack.account env must name its tools' own settings: {bad}")
        if self.env and not self.home and not any("{account}" in v for v in self.env.values()):
            raise ValueError("pack.account env points its tools at the account folder")
        strange = sorted(set(self.platform_home) - set(PLATFORMS))
        if strange:
            raise ValueError(f"pack.account platform_home names no platform: {strange}")
        for h in (*self.home, *(x for v in self.platform_home.values() for x in v)):
            if not h or _escapes(h) or h in (".", "./") \
                    or PurePosixPath(h).parts[0] in (".ssh", ".gnupg", ".haskap", ".claude", ".codex"):
                raise ValueError(f"pack.account home names a vendor's own folder under a home: "
                                 f"{h!r}")
        if not self.signin.strip():
            raise ValueError("pack.account signin is the vendor's own sign-in command")
        if self.required and self.adds:
            raise ValueError("pack.account adds says what an optional account adds")
        for f in (self.state_file, *self.state_also):
            if not f or _escapes(f):
                raise ValueError("pack.account state_file is a file in the account folder")
        return self


class Pack(_Strict):
    hosts: tuple[str, ...]
    skills: tuple[PackSkill, ...] = ()
    # The listed entry whose pinned source ``skills``' folders are in, when not this pack's own
    #   ("" for its own): a non-free entry that gives a free pack's skills for its vendor's
    #   program (SteamCMD for Game Dev Skills' steam-publish skill), those skills read from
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
    # The vendor programs its runs cannot do without (adapters/index.yaml requirements, each
    #   with a manifest, pins, licence and installation of its own and no card), with what each
    #   asks of the person, in words its card says after "Needs" ({"android-sdk": "Google's
    #   Android SDK and your acceptance of its licence"}). Installed with it, its licence accepted
    #   first; its tools and settings given to every run as a companion's are
    #   (harness.entries.broker, _companions).
    requires: dict[str, str] = Field(default_factory=dict)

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
    # Haskap's own shims in its adapter folder that its host runs as commands, by command name
    #   ({"browser-use": "shim/browser-use"}: a pack's CLI on its pinned environment, at its
    #   relay browser): each a link first on its host's PATH beside ``tools``
    #   (harness.entries.packs.tools), the shim's folder read-only in its host's jail.
    adapter_tools: dict[str, str] = Field(default_factory=dict)
    # Haskap's own shims in its adapter folder on some platforms only (PLATFORMS), by platform
    #   then command name: a program its source's own scripts call that such a computer lacks
    #   (rsync on Windows: {"windows-x64": {"rsync": "shim/rsync.py"}}), given as ``tools`` are.
    platform_adapter_tools: dict[str, dict[str, str]] = Field(default_factory=dict)
    # The sign-ins of sites the person chooses from a browser on this computer, which the pack's
    #   own cookie import reads from that browser's folder and keyring (gstack's
    #   setup-browser-cookies): its adapter folder's browser_signins.py lists the browsers'
    #   profiles and sites for its Setup, keeps the choice and, before each run on this computer,
    #   makes the jail's copy of the chosen sites' cookies alone under a key of the run's own
    #   (harness.entries.broker, harness.ui.entries_routes).
    browser_signins: bool = False
    # A file in the pack's adapter folder whose text its host is given before the task: how
    #   the pack is used in Haskap's sandbox and where its outputs go. In it, "{outputs}" is
    #   the run's outputs folder and "{install}" the pack's installation
    #   (harness.entries.packs.brief).
    brief: str = ""
    # MCP servers it gives its host, by the name the host calls them by (harness.entries.packs
    #   .mcp_servers; adapters/claude_code_adapter/runner.py).
    mcp: dict[str, PackMcp] = Field(default_factory=dict)
    # Remote MCP servers it gives its host on the person's own accounts (PackRemoteMcp), by the
    #   name the host calls them by (harness.entries.packs.remote_mcp_servers).
    remote_mcp: dict[str, PackRemoteMcp] = Field(default_factory=dict)
    # Settings its tools read from the environment (their own documented switches, such as
    #   telemetry off), set in its host's jail beside the host's own (harness.entries.broker):
    #   never one of Haskap's or a control's (_PACK_ENV_REFUSED), never over one the host set.
    #   "{install}" in a value is the pack's read-only installation. A pack whose git pushes with
    #   the person's account has its commits made by them: PACK_PERSON's lines.
    env: dict[str, str] = Field(default_factory=dict)
    # More such settings on one platform alone, by platform (PLATFORMS), over env's there
    #   (CodeQL's Python extractor told on Windows to start `python`, as it has no `py` there).
    platform_env: dict[str, dict[str, str]] = Field(default_factory=dict)
    # Its own Python environment in its installation (install.method pip-venv: "venv"), for a
    #   pack whose scripts its host runs with `python3`: that environment's bin folder is put
    #   first on its host's PATH (after its tools), so `python3` is the environment's own, with
    #   its pinned packages (harness.entries.broker). A link to its python would not do: Python
    #   finds its environment beside the program it was started as.
    python: str = ""
    # Whether its pinned source is on that environment's path too (PYTHONPATH), for a project run
    #   from its source (install.source_use: path) whose skills have the host write programs
    #   that import it (ShinkaEvolve's evaluate.py).
    python_source: bool = False
    # Folders of its installation its skills name by a fixed path under the home, by that path
    #   (gstack's skills run ~/.claude/skills/gstack/bin/...: {".claude/skills/gstack": "gstack"}):
    #   each a link at that place in its host's jail home to the folder, which is read-only with
    #   the rest of the installation (harness.entries.broker). Only a link: the host reads no
    #   settings or skills from it (a pack's skills are its run's only ones), and it can change
    #   nothing through it.
    home_links: dict[str, str] = Field(default_factory=dict)
    # Folders under its host's home where its scripts keep what a later run reads (claude-seo's
    #   drift baselines, ".cache/claude-seo"): each held in the home Haskap keeps for the pack
    #   (sandbox.home: harness.entries.homes) and bound read-write at that place in its host's
    #   jail home, on this computer (harness.entries.broker). A machine's run starts without
    #   them. () (the default): what its scripts write under the home ends with the run.
    keeps: tuple[str, ...] = ()
    # A writable copy of its pinned source its host works in (PackWorkdir); its brief names it
    #   "{workdir}".
    workdir: PackWorkdir | None = None
    # A writable copy of a folder of its installation kept across its runs (PackCheckout: a
    #   tool collection whose launchers expect their own writable checkout).
    checkout: PackCheckout | None = None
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
    # A folder of its source holding its own sub-agents as its author wrote them for Codex, one
    #   TOML file each (harness.entries.packs.codex_agents), given on every host as that host's
    #   own sub-agents: on Codex as written, on Claude Code and OpenCode under the same name with
    #   "-" for "_" and the same instructions (impeccable's skill calls them so on each).
    codex_agents: str = ""
    # For a pack that is a marketplace of several Claude Code plugins (Trail of Bits'), or one
    #   plugin given whole ("." for the source itself): the
    #   folders of its source each holding one plugin (.claude-plugin/plugin.json naming it),
    #   each offered whole as a plugin of its own under its own name, as its marketplace
    #   installs it (harness.entries.packs.pack_plugins): its skills, sub-agents, slash
    #   commands, hooks (each command a hook runs checked by Haskap first) and Workflow
    #   scripts, read-only. On Codex its sub-agents are agent roles and on OpenCode its
    #   sub-agents are agents and its commands commands (harness.entries.packs); its command
    #   hooks run on both (adapters/_shared/skills.plugin_hooks).
    plugins: tuple[str, ...] = ()
    # For a plugin of ``plugins`` whose hooks are for a project set up for them (Cloud and DevOps
    #   Skills' protect-mcp: a policy or a key in the project), by the plugin's name: the files of
    #   the working copy one of which must be there for its hooks to do anything, looked for each
    #   time. Its marketplace has a person install such a plugin by itself; here the pack's
    #   plugins come together.
    hooks_when: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # Whether its own programs write Workflow scripts as it works, which its host starts with
    #   Claude Code's Workflow tool (Academic Research Skills' screening), where its plugins
    #   hold none themselves. Read on Claude Code only; no other host has that tool.
    workflow_tool: bool = False
    # Its own account with its vendor, kept for the person by Haskap (PackAccount); None for
    #   a pack with none.
    account: PackAccount | None = None
    # Programs of the person's own its runs use where the person named their folder
    #   (PackOwnProgram).
    own_programs: tuple[PackOwnProgram, ...] = ()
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
    # Its accounts whose keys never enter its host's jail, whose commands could read them: an own
    #   client's that only its own runs use (ShinkaEvolve's Weights & Biases, which none of its
    #   skills uses), and one only its sender on this computer uses, once the person has said yes
    #   (Frontend Slides' Vercel: harness.entries.senders).
    accounts_apart: tuple[str, ...] = ()
    # "read" or "full": the keys of the accounts its host is given stay outside its jail, where a
    #   placeholder works at that account's own server alone, as harness.entries.contract
    #   .LaunchPlan.keys_outside does for a launch of its own (DuckDB's database servers).
    keys_outside: Literal["", "read", "full"] = ""
    # False: the accounts its manifest declares are for its own entry points alone (OSV-Scanner's
    #   scan signs in to the person's registries; its pack's host agent is given none of them,
    #   nor their servers).
    host_accounts: bool = True
    # Host agents whose pinned client its scripts start as a command inside its host's jail
    # (skill-creator's `claude -p`): "claude-code" gives `claude`, the pinned Claude Code
    # under Haskap's controls (adapters/_shared/injail/nested_claude.py), its model requests
    # on the pack's "anthropic" tool route (a grant of the run; on the Claude plan, answered
    # by the plan's own client when the route is ``plan``). "codex" gives `codex`, the pinned
    # Codex under Haskap's controls (adapters/_shared/injail/nested_codex.py: `codex exec`,
    # `codex app-server` on stdio and `codex login status`), its model requests on the pack's
    # "openai" tool route (on the ChatGPT plan, answered by the plan's own client when the route
    # is ``plan``).
    # "gemini-cli" gives `gemini`, the gemini-cli entry's pinned Gemini CLI under Haskap's controls
    # (adapters/_shared/injail/nested_gemini.py: a headless prompt), its model requests on the
    # pack's "gemini" tool route (the person's Gemini API key), when that entry is installed.
    # "antigravity" gives `agy` (adapters/_shared/injail/nested_agy.py: a headless prompt that may
    # read the project), its requests on the pack's "antigravity" tool route, each answered by the
    # person's own signed-in Antigravity CLI outside the jail.
    clients: tuple[Literal["claude-code", "codex", "gemini-cli", "antigravity"], ...] = ()
    # An entry of its own (kind own-client) whose project also gives a coding agent its tools (its
    # MCP server, its skill): the controls its entry points that run on its hosts (those that
    # ``uses`` a host's) deliver, exactly as its hosts deliver them (harness.entries.packs
    # .problems), beside the entry's own ``controls`` for the runs of its own program. {} for a
    # skill pack, whose controls are its hosts' already.
    controls: dict[str, str] = Field(default_factory=dict)

    @field_validator("controls")
    @classmethod
    def _controls(cls, v: dict[str, str]) -> dict[str, str]:
        return controls_checked(v) if v else v

    @field_validator("accounts_env")
    @classmethod
    def _accounts_env(cls, v: str) -> str:
        if v and (_escapes(v) or v.endswith("/")):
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
                # ("." for a source that is one plugin itself.)
                if p != ".":
                    _inside(p, "a pack.plugins folder")
            if len(set(self.plugins)) != len(self.plugins):
                raise ValueError("pack.plugins names a folder twice")
        for files in self.hooks_when.values():
            if not files:
                raise ValueError("pack.hooks_when names no file")
            for f in files:
                _inside(f, "a pack.hooks_when file")
        unknown = [h for h in self.hosts if h not in PACK_HOSTS]
        if unknown:
            raise ValueError(f"pack.hosts {unknown} are not host agents a pack runs on "
                             f"({', '.join(PACK_HOSTS)})")
        names = [s.name for s in self.skills]
        if len(set(names)) != len(names):
            raise ValueError("pack.skills must name its skills each once")
        stray = sorted({s.source for s in self.skills if s.source} - set(self.companions))
        if stray:
            raise ValueError(f"pack.skills' sources {stray} are not among its companions")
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
        for name, path in self.adapter_tools.items():
            if not _TOOL_NAME.match(name) or name in self.tools:
                raise ValueError(f"pack.adapter_tools: {name!r} is not a command name of its own")
            _inside(path, f"pack.adapter_tools {name}")
        for plat, named in self.platform_adapter_tools.items():
            if plat not in PLATFORMS:
                raise ValueError(f"pack.platform_adapter_tools names an unknown platform {plat!r}")
            for name, path in named.items():
                if not _TOOL_NAME.match(name) or name in self.tools \
                        or name in self.adapter_tools \
                        or name in self.platform_tools.get(plat, {}):
                    raise ValueError(f"pack.platform_adapter_tools: {name!r} is not a command "
                                     "name of its own")
                _inside(path, f"pack.platform_adapter_tools {plat} {name}")
        for name in self.container_tools:
            if not _TOOL_NAME.match(name) or name in self.tools:
                raise ValueError(f"pack.container_tools: {name!r} is not a command name of "
                                 "its own")
        if self.brief:
            _inside(self.brief, "pack.brief")
        for where, what in self.home_links.items():
            _inside(where, "a pack.home_links place")
            _inside(what, "a pack.home_links folder")
            if Path(where).parts[0] in (".ssh", ".gnupg", ".haskap", ".config", ".local") \
                    or len(Path(where).parts) < 2:
                raise ValueError(f"pack.home_links {where!r} is a folder of its own under a "
                                 "home, never a home's own settings or keys")
            if not (self.tools or self.platform_tools):
                raise ValueError("pack.home_links are folders of its installation, which its "
                                 "host reads with its tools: name them")
        for where in self.keeps:
            _inside(where, "a pack.keeps folder")
            first = Path(where).parts[0]
            # (A hidden folder at a home's top is another program's settings: name one in it.)
            if (len(Path(where).parts) < 2 and first.startswith(".")) or first in (
                    ".ssh", ".gnupg", ".haskap"):
                raise ValueError(f"pack.keeps {where!r} is a folder of its own under a home, "
                                 "never a home's own settings or keys")
        if len(set(self.keeps)) != len(self.keeps):
            raise ValueError("pack.keeps names a folder twice")
        if self.python:
            _inside(self.python, "pack.python")
        for path in self.libraries:
            _inside(path, "pack.libraries")
        if len(set(self.libraries)) != len(self.libraries):
            raise ValueError("pack.libraries names a folder twice")
        stray = sorted(set(self.platform_env) - set(PLATFORMS))
        if stray:
            raise ValueError(f"pack.platform_env names platforms Haskap has not: {stray}")
        every = [*self.env.items(), *(kv for named in self.platform_env.values()
                                      for kv in named.items())]
        bad = [k for k, v in every if PACK_PERSON.get(k) != v and (
               not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k) or "{person:" in v
               or k in _PACK_ENV_REFUSED or k.startswith(_PACK_ENV_REFUSED_PREFIXES)
               or (k.endswith(_PACK_ENV_REFUSED_SUFFIXES) and not (
                   k in _PACK_ENV_INSTALL_PATHS and v.startswith("{install}/"))))]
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
        if "gemini-cli" in self.clients and not any(r.provider == "gemini"
                                                    for r in self.tool_routes):
            raise ValueError("pack.clients gemini-cli reaches Gemini's models on the pack's "
                             "gemini tool route: name one")
        if "antigravity" in self.clients and not any(r.provider == "antigravity"
                                                     for r in self.tool_routes):
            raise ValueError("pack.clients antigravity is answered on the pack's antigravity "
                             "tool route: name one")
        if "codex" in self.clients and not any(r.provider == "openai"
                                               for r in self.tool_routes):
            raise ValueError("pack.clients codex reaches OpenAI's models on the pack's openai "
                             "tool route: name one")
        return self

    # Returns: Its tools' settings on ``platform`` (a PLATFORMS name): env, with that
    #   platform's platform_env over it.
    def env_on(self, platform: str) -> dict[str, str]:
        return {**self.env, **self.platform_env.get(platform, {})}

    # The highest risk tier of the skills it offers; a pack whose host runs its tools is R1
    # at least (each command checked first), as is one whose plugin hooks run its programs.
    @property
    def tier(self) -> str:
        tiers = [s.risk for s in self.skills] + (["R1"] if self.tools or self.mcp
                                                  or self.adapter_tools
                                                  or self.platform_adapter_tools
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
# graph's "usually about N min" before a person has runs of their own, harness.host.step_time).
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


# When another entry is the better choice (Choose.instead): ``entry``, its id, and ``when``, the
# rest of "choose it when ...".
class Instead(_Strict):
    entry: str
    when: str = Field(min_length=10, max_length=200)

    @field_validator("entry")
    @classmethod
    def _entry(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("choose.instead names a catalog entry by its id")
        return v


# What Haskap chooses the entry by, against the others that serve the same need
# (harness.entries.overlaps.NEEDS, named under ``for``): what it is best at, when to choose another
# one, and what about it takes time that its other fields do not say (where it runs, its memory,
# its containers and its size are read from those: harness.haskap_agents.entry_choice). Read by a
# model only, so it is in English. Each fact is taken from ``sources``: files of its pinned
# source, or manifest.yaml for what this adapter does. One with no source is left out.
class Choose(_Strict):
    needs: tuple[str, ...] = Field(alias="for", min_length=1)
    best_at: str = Field(min_length=30, max_length=280)
    instead: tuple[Instead, ...] = Field(min_length=1, max_length=4)
    takes: tuple[str, ...] = Field(default=(), max_length=3)
    sources: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _sound(self) -> Choose:
        from harness.entries.overlaps import NEEDS

        unknown = [n for n in self.needs if n not in NEEDS]
        if unknown or len(set(self.needs)) != len(self.needs):
            raise ValueError(f"choose.for names known needs once each (unknown: {unknown}; "
                             f"known: {', '.join(NEEDS)})")
        ids = [x.entry for x in self.instead]
        if len(set(ids)) != len(ids):
            raise ValueError("choose.instead names an entry once")
        if any(not 10 <= len(t) <= 200 for t in self.takes):
            raise ValueError("choose.takes says each thing in 10 to 200 characters")
        for s in self.sources:
            _inside(s, "choose.sources")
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
    # Whether it also keeps between runs what its run's Hub client downloads that is none of
    #   ``revisions`` (another skill's models and datasets), as a person's own Hugging Face cache
    #   keeps it between sessions: in a folder of its own beside the checked files, only as the
    #   Hub lays it out, never checked against a record (harness.entries.entry_cache HUB). False:
    #   only the pinned revisions are kept, everything else removed after each run.
    keep_other_downloads: bool = False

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


# Returns: ``v`` when it delivers every control (CONTROLS), each by a mechanism it has
#   (DELIVERY): an entry's controls, or its agent mode's (pack.controls).
def controls_checked(v: dict[str, str]) -> dict[str, str]:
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


class EntryManifest(_Strict):
    schema_: int = Field(alias="schema")
    id: str
    name: str
    summary: str
    outcome: str
    # "skill-pack": a set of Agent Skills run on a host agent entry (``pack``), which makes
    #   its model requests: it has no install of its own (``install.method: none``; a pack
    #   that gives its host an engine's programs installs them as a release) and no
    #   ``models`` (its host's), and its entry points ``uses`` one of its host's, but any that
    #   starts its project's own program for the person, with no model (EntryPoint.controls).
    # "own-client" with a ``pack`` too: a program of its own whose project also gives a coding
    #   agent its tools (its MCP server, its skill: OSV-Scanner's experimental-mcp, browser-use's
    #   skill). One entry, as one project: its entry points with ``argv`` run its own program on
    #   its own ``models`` and ``controls``; those that ``uses`` a host's run on its pack's hosts
    #   as a skill pack's do, delivering ``pack.controls`` (on_host).
    kind: Literal["host-agent", "own-client", "skill-pack"]
    # The catalog shelf it sits on, and its group on a shelf that has groups
    # (harness.entries.shelves), chosen by hand. Required of every listed entry
    # (harness.entries.registry); None only for an adapter that is not listed.
    shelf: str | None = None
    group: str | None = None
    # What tells it apart from the entries that serve the same need (Choose); None for one with
    # nothing like it in the catalog (tests/entries/test_choose_facts.py names those).
    choose: Choose | None = None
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
    # A skill pack's hosts and skills (kind skill-pack), or an own client's agent mode (kind
    #   own-client: what its entry points that run on a host give it).
    pack: Pack | None = None
    # The parts of its project under a licence that is not free, by name (NonFreePart): each
    #   kept in nonfree_upstream/<id>/<name> (part_path); {} for an entry with none.
    nonfree_parts: dict[str, NonFreePart] = Field(default_factory=dict)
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

    # Returns: ``data`` without its skill pack's container tools where this platform's needs
    #   (sandbox.platform_needs) leave the container engine out, as its engine images are
    #   (Sandbox._here): there its programs are its own installation's (pack.platform_tools).
    @model_validator(mode="before")
    @classmethod
    def _containers_here(cls, data):
        if not isinstance(data, dict):
            return data
        sandbox, pack = data.get("sandbox"), data.get("pack")
        here = (sandbox or {}).get("platform_needs", {}) if isinstance(sandbox, dict) else {}
        if not isinstance(pack, dict) or not pack.get("container_tools") \
                or not isinstance(here, dict) or _platform_key() not in here \
                or "container-engine" in (here[_platform_key()] or ()):
            return data
        return dict(data, pack={k: v for k, v in pack.items() if k != "container_tools"})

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

    # Returns: self when what it is chosen by names other entries, never itself.
    @model_validator(mode="after")
    def _choose_others(self) -> EntryManifest:
        if self.choose is not None and self.id in {x.entry for x in self.choose.instead}:
            raise ValueError("choose.instead names other entries, not this one")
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
        if self.compute.platforms:
            extra = [p for p in self.compute.platforms if p not in self.install.release_platforms
                     and self.install.method_on(p) == "release"]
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
            return tuple(p for p in PLATFORMS if p in self.install.release_platforms)
        if self.install.extra:
            return tuple(p for p in PLATFORMS if p in self.install.extra)
        return DEFAULT_PLATFORMS

    # Returns: The pin this entry's parts for ``platform`` (a Mac's or Windows') were made for, in
    #   short_pin's form (upstream.other_systems), or "" where nothing says, as for Linux.
    def made_for(self, platform: str) -> str:
        if platform.startswith("linux-"):
            return ""
        made = self.upstream.other_systems
        return made.get(platform, "") if isinstance(made, dict) else made

    # Returns: Whether the pin moved on since this entry's parts for ``platform`` were made: it
    #   has a build for that Mac or Windows platform, recorded for another pin than this one.
    def behind_on(self, platform: str) -> bool:
        made = self.made_for(platform)
        return (platform in self.platforms and bool(made)
                and made != self.upstream.short_pin)

    # Returns: Whether a run of entry point ``point`` (any of them when None) shows the person a
    #   live preview: the servers it starts in its jail (sandbox.preview), or the terminal it
    #   opens (EntryPoint.terminal).
    def shows_preview(self, point: EntryPoint | None = None) -> bool:
        return self.sandbox.preview or any(
            p.terminal for p in ((point,) if point is not None else self.entry_points))

    # Returns: The exception for ``connection`` on ``compute``, or None.
    def exception(self, connection: str, compute: str) -> SupportException | None:
        return next((x for x in self.exceptions
                     if x.connection == connection and compute in x.compute), None)

    # Returns: ``v`` when it names host agents (ORCHESTRATOR_AGENTS), each once.
    @field_validator("agents")
    @classmethod
    def _agents(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(v)) != len(v) or any(a not in ORCHESTRATOR_AGENTS for a in v):
            raise ValueError(f"agents must name host agents ({', '.join(ORCHESTRATOR_AGENTS)}), "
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
        return controls_checked(v)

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
        self._parts_coherent()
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
        if self.pack is not None and self.pack.controls and not searches \
                and self.pack.controls["search"] not in ("blocked", "recorded"):
            raise ValueError("an agent mode without search of its own delivers its hosts' "
                             "search control (pack.controls search)")
        if self.pack is not None and self.pack.accounts_env and not self.accounts:
            raise ValueError("pack.accounts_env holds the keys of the accounts it declares "
                             "(accounts), and it declares none")
        if self.pack is not None and self.pack.remote_mcp:
            from harness.entries import accounts as _accounts

            for name, r in self.pack.remote_mcp.items():
                if r.account not in self.accounts:
                    raise ValueError(f"pack.remote_mcp {name}'s account {r.account!r} is not "
                                     "among its accounts")
                a = _accounts.ACCOUNTS.get(r.account)
                fields = {f.env: f for f in a.fields} if a is not None else {}
                if r.token_env not in fields or (r.url_env and r.url_env not in fields) \
                        or (r.basic_user_env and r.basic_user_env not in fields):
                    raise ValueError(f"pack.remote_mcp {name} names a field its account "
                                     f"{r.account!r} does not have")
                if r.url_env and fields[r.url_env].secret:
                    raise ValueError(f"pack.remote_mcp {name}'s address is a plain field of its "
                                     "account, never a secret one")
        for prog in (self.pack.own_programs if self.pack else ()):
            from harness.entries import accounts as _accounts

            a = _accounts.ACCOUNTS.get(prog.account)
            fields = {f.env: f for f in a.fields} if a is not None else {}
            if prog.account not in self.accounts or prog.field not in fields \
                    or fields[prog.field].secret:
                raise ValueError(f"pack.own_programs {prog.name}'s folder is a plain field of "
                                 "one of its accounts")
        stray = [f"{name}: {a}" for name, s in (self.pack.mcp if self.pack else {}).items()
                 for a in (*s.by_account, *((s.account,) if s.account else ()))
                 if a not in self.accounts]
        if stray:
            raise ValueError(f"pack.mcp by_account names accounts it does not declare: {stray}")
        if self.pack is not None and self.pack.keeps and not self.sandbox.home:
            raise ValueError("pack.keeps are held in the home Haskap keeps for it: sandbox.home")
        stray = [a for a in self.account_use if a not in self.accounts]
        if stray:
            raise ValueError(f"account_use names accounts it does not declare: {stray}")
        stray = [h for h in self.network.http_hosts if h not in self.network.hosts]
        if stray:
            raise ValueError(f"network.http_hosts are among its hosts: {stray}")
        stray = [a for a in self.network.on_request if a and a not in self.accounts]
        if stray or (self.network.on_request and not self.network.input_hosts):
            raise ValueError("network.on_request is given with input_hosts, each account it "
                             f"names one it declares: {stray}")
        stray = [p for i in self.network.inbound for p in i.entry_points
                 if p not in {e.id for e in self.entry_points}]
        if stray:
            raise ValueError(f"network.inbound names entry points it does not have: {stray}")
        if self.sandbox.windows_web_calls and self.network.web != "public":
            raise ValueError("sandbox.windows_web_calls carries a program's own connections to the "
                             "public web: it needs network.web: public")
        if any(p.exposes and not self.shows_preview(p) for p in self.entry_points):
            raise ValueError("an entry point that exposes a port has sandbox.preview or a "
                             "terminal of its own (its bridge carries the port in)")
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

    # Its non-free parts belong to a free entry with a source of its own, each named as a folder
    # and used by a skill it offers; a skill's part is one of them. A skill's platforms are some
    # of its entry's.
    def _parts_coherent(self) -> None:
        from harness.entries import areas

        named = set(self.nonfree_parts)
        used = {s.part for s in (self.pack.skills if self.pack else ()) if s.part}
        if named and (self.source is None or not areas.is_free(self.upstream.licence)):
            raise ValueError("nonfree_parts are the parts of a free entry with its own source "
                             "that are not free (a non-free entry is all in nonfree_upstream/)")
        bad = [n for n in named if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", n)]
        if bad:
            raise ValueError(f"nonfree_parts names {bad} are not folder names")
        if used - named:
            raise ValueError(f"pack.skills name parts it does not have: {sorted(used - named)}")
        if named - used:
            raise ValueError(f"nonfree_parts {sorted(named - used)} offer no skill")
        # A skill offered on some platforms only names platforms its entry runs on, and not all.
        for s in self.pack.skills if self.pack else ():
            if s.platforms and (set(s.platforms) - set(self.platforms)
                                or set(self.platforms) <= set(s.platforms)):
                raise ValueError(f"pack.skills {s.name}: its platforms {list(s.platforms)} are "
                                 f"some of its entry's ({', '.join(self.platforms)}), not all")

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
        env = {**self.pack.env, **{k: v for named in self.pack.platform_env.values()
                                   for k, v in named.items()}} if self.pack is not None else {}
        clash = sorted(k for k in CACHE_ENV if k in env)
        if clash:
            raise ValueError(f"pack.env sets {', '.join(clash)}, which its model cache sets")

    # A skill pack has its hosts' model routes and install, a source of its own, entry
    # points that each use a host's (or are its project's own, with no model), and a risk tier no
    # lower than its riskiest skill's; any other entry has none of a pack's parts.
    def _pack_coherent(self) -> None:
        uses = [e.id for e in self.entry_points if e.uses]
        if self.sandbox.stack is not None and self.kind != "skill-pack":
            raise ValueError("a service stack (sandbox.stack) is given to a skill pack only "
                             "so far")
        mode = self.kind == "own-client" and self.pack is not None
        if self.kind != "skill-pack" and not mode:
            if self.pack is not None or self.models is None or uses \
                    or self.install.method == "none":
                raise ValueError("pack, entry points that use a host's, install.method none "
                                 "and a missing models are for a skill pack only (and an own "
                                 "client's agent mode: its pack and the entry points its hosts "
                                 "run); every other entry routes its own models")
            return
        if mode:
            # An own client's agent mode: its own program's entry points and models beside the
            # entry points its hosts run, with the controls they deliver.
            if self.models is None or self.install.method == "none" or not uses \
                    or len(uses) == len(self.entry_points) or not self.pack.controls \
                    or self.source is None:
                raise ValueError("an own client's agent mode (pack) keeps its own models, "
                                 "install and entry points beside one or more that use a "
                                 "host's, and names the controls those deliver (pack.controls)")
        elif self.pack is None or self.models is not None or self.source is None \
                or self.pack.controls:
            raise ValueError("a skill pack names its hosts and skills (pack), keeps its "
                             "pinned source (source), and has no models of its own, nor "
                             "pack.controls (its controls are its hosts')")
        elif not uses or any(not e.uses and not e.controls for e in self.entry_points):
            # Beside them it may have entry points of its own (EntryPoint.controls).
            raise ValueError("each entry point of a skill pack uses one of its hosts', but one "
                             "of its own (argv or shim), which calls no model (model: false) "
                             "and says its controls")
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", i) or i == self.id or not w.strip()
               for i, w in self.pack.requires.items()):
            raise ValueError("pack.requires names the vendor programs it needs by their ids, "
                             "each with what it asks of the person in words")
        if self.pack.python and not (self.install.method == "pip-venv" or (
                self.install.method == "release" and self.install.lockfile)):
            raise ValueError("a skill pack's pack.python is its own Python environment "
                             "(install.method pip-venv, or a release with a lockfile)")
        if self.pack.python_source and not (self.pack.python
                                            and self.install.source_use == "path"):
            raise ValueError("pack.python_source puts the source of a project run from it "
                             "(install.source_use: path) on its own pack.python's path")
        if set(self.pack.accounts_apart) - set(self.accounts):
            raise ValueError("pack.accounts_apart names accounts of the entry that its host's "
                             "jail is not given")
        c = self.pack.checkout
        if c is not None:
            stray = sorted({*((c.optional,) if c.optional else ()), *c.data.values()}
                           - set(self.install.optional_data))
            if stray:
                raise ValueError(f"pack.checkout names optional data it does not have: {stray}")
        self._pack_containers_coherent()
        mounted = [rel for t in self.pack.container_tools.values() for rel in t.mounts.values()]
        # (Its own program run by Haskap's shim of its name alone: DuckDB, started with its settings.)
        shimmed = self.pack.adapter_tools and any(
            v.startswith("{install}/") for v in self.pack.env.values())
        if self.pack.tools or self.pack.platform_tools or self.pack.mcp or self.pack.python \
                or mounted or shimmed:
            # Its tools and servers are its own installation's programs, installed as
            # pinned: a release (an engine, and the environment its MCP server runs in), or,
            # for an engine that is Python alone, a hash-locked Python environment, or for one
            # that is Node packages, npm ci from its lockfile (the Excalidraw CLI).
            # (On each platform it gives them on: its tools and servers everywhere, its
            # platform_tools on their own platforms, each where install.platform_method says.)
            on = (self.platforms if self.pack.tools or self.pack.mcp or self.pack.python
                  or mounted or shimmed else tuple(self.pack.platform_tools))
            if any(self.install.method_on(p) not in ("release", "pip-venv", "npm-ci")
                   for p in on):
                raise ValueError("a skill pack with tools installs them as a release "
                                 "(install.method: release), a Python environment "
                                 "(pip-venv) or Node packages (npm-ci)")
            released = self.install.method == "release" \
                or "release" in self.install.platform_method.values()
            for plat, prog in ({"": self.install.program, **self.install.programs}.items()
                               if released and not mode else ()):
                # Its program on each platform is one of its tools there (an own client's is
                # its own program, run by its own entry points). (An MCP server's command on
                # Windows is its Windows build: the name with .exe.)
                mcp = [s.platform_commands.get(plat, s.command) if plat else s.command
                       for s in self.pack.mcp.values()]
                if plat.startswith("windows"):
                    mcp += [c + ".exe" for c in mcp]
                given = (*self.pack.tools.values(), *mcp,
                         *(self.pack.platform_tools.get(plat, {}).values() if plat else
                           (v for named in self.pack.platform_tools.values()
                            for v in named.values())))
                # One run by Haskap's own shim of its name (pack.adapter_tools), which pack.env
                # tells where it is (VHS).
                by_shim = [v.removeprefix("{install}/") for v in self.pack.env.values()
                           if self.pack.adapter_tools and v.startswith("{install}/")]
                given += tuple(by_shim)
                if plat.startswith("windows"):
                    given += tuple(p + ".exe" for p in by_shim)
                if plat.startswith("windows"):
                    # On Windows a tool is also its .exe or .bat (harness.entries.packs.tools
                    # finds either where the name alone is not there).
                    given += tuple(t + s for t in self.pack.tools.values()
                                   for s in (".exe", ".bat"))
                if prog not in given and not any(Path(rel) in Path(prog).parents
                                                 for rel in mounted):
                    raise ValueError("a skill pack's install.program must be one of its tools "
                                     "(or a file of a folder its container tools mount, or of "
                                     "the bootstrapper its account seeds)")
        elif self.install.method != "none":
            raise ValueError("a skill pack installs nothing (install.method: none) unless it "
                             "gives its host tools")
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


# Parsed manifests by (path, mtime, size, whether what is used from another device is offered): a manifest is frozen once checked, and the
# catalog asks for the same ones thousands of times a request (every card's hosts, needs
# and requirements look other entries up), so each file is parsed and validated once until
# it changes on disk. A changed file (a newer pin, a test's own manifest) is read again.
_LOADED: dict[tuple[str, int, int, bool], EntryManifest] = {}
_LOADED_LOCK = threading.Lock()


# Returns: Manifest document ``data`` without its entry points that are used from another device
#   (EntryPoint.from_afar), their graphs and signals, and the accounts only they use.
def near(data: dict) -> dict:
    points = [p for p in data.get("entry_points") or () if isinstance(p, dict)]
    gone = {p.get("id") for p in points if p.get("from_afar") is True}
    if not gone:
        return data
    left = [p for p in points if p.get("id") not in gone]
    theirs = {a for p in points if p.get("id") in gone for a in p.get("service_accounts") or ()} \
        - {a for p in left for a in p.get("service_accounts") or ()}
    out = {**data, "entry_points": left,
           "accounts": [a for a in data.get("accounts") or () if a not in theirs]}
    for key in ("graph", "signals"):
        part = data.get(key)
        if isinstance(part, dict) and isinstance(part.get("entry_points"), dict):
            out[key] = {**part, "entry_points": {
                k: v for k, v in part["entry_points"].items() if k not in gone}}
    return out


# Returns: The manifest in ``path``, checked.
# Errors: ValueError naming the file and every problem (a pydantic ValidationError is a
#   ValueError), or for a file that is not a YAML mapping.
def load(path: Path) -> EntryManifest:
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        st = None  # the read below raises as it always has
    from harness.runtime import remote_access

    afar = remote_access.offered()
    key = (str(path), st.st_mtime_ns, st.st_size, afar) if st is not None else None
    if key is not None:
        with _LOADED_LOCK:
            got = _LOADED.get(key)
        if got is not None:
            return got
    # (With PyYAML's compiled reader where it has one: the same answer in an eighth of the time.)
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a manifest (a YAML mapping)")  # noqa: TRY004
    try:
        made = EntryManifest.model_validate(data if afar else near(data))
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if key is not None:
        with _LOADED_LOCK:
            if len(_LOADED) > 512:
                _LOADED.clear()
            _LOADED[key] = made
    return made


# Returns: Where part ``name`` of manifest ``m`` (its nonfree_parts) keeps its pinned source,
#   relative to the checkout: nonfree_upstream/<its id>/<name>.
def part_path(m, name: str) -> str:
    return f"nonfree_upstream/{m.id}/{name}"


# Returns: Whether entry point ``point`` (an EntryPoint, or its id) of manifest ``m`` runs on one
#   of its pack's hosts: every entry point of a skill pack, and those of an own client's agent
#   mode that use a host's (EntryPoint.uses). Without a point, whether any of its entry points
#   does.
def on_host(m, point=None) -> bool:
    if getattr(m, "pack", None) is None:
        return False
    if point is None:
        return any(p.uses for p in m.entry_points)
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    return point is not None and bool(point.uses)


# Returns: Whether entry point ``point`` (an EntryPoint, or its id) of skill pack ``m`` is one of
#   its own: its project's program, with no host agent and no model (EntryPoint.controls).
def own_point(m, point) -> bool:
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    return m.kind == "skill-pack" and point is not None and not point.uses


# Returns: Whether a host's run with skill pack ``m`` reads public web pages itself: its entry
#   does (network.web: public), or its entry point that runs on a host does (EntryPoint.web:
#   auto-editor's agent mode, its own runs being offline). The second not on macOS, whose jail
#   cannot send every connection to the way out (harness.entries.needs.MAC_NETWORK): there the
#   run goes on without the web.
def agent_web(m) -> bool:
    if getattr(getattr(m, "network", None), "web", "none") == "public":
        return True
    return sys.platform != "darwin" and any(
        getattr(p, "uses", "") and getattr(p, "web", "") == "public"
        for p in getattr(m, "entry_points", ()) or ())


# Returns: The controls entry point ``point`` (an EntryPoint, or its id; its first when None) of
#   manifest ``m`` delivers: its own (a skill pack's own entry point: EntryPoint.controls), its
#   agent mode's (pack.controls) where it runs on a host (on_host), else the entry's own.
def controls_of(m, point=None) -> dict[str, str]:
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    if point is None and m.entry_points:
        point = m.entry_points[0]
    if own := getattr(point, "controls", None):
        return dict(own)
    mode = getattr(getattr(m, "pack", None), "controls", None)
    return dict(mode) if mode and on_host(m, point) else dict(m.controls)


# Returns: Whether entry point ``point`` (its id, or the point) of manifest ``m`` calls the run's
#   model: its entry calls one (models.protocol is not "none") and the point does not say it
#   never does (EntryPoint.model False), or it runs on a host agent (on_host), which does.
#   Without a point, whether the entry does.
def calls_model(m, point=None) -> bool:
    if isinstance(point, str):
        point = next((p for p in getattr(m, "entry_points", ()) if p.id == point), None)
    if point is not None and getattr(m, "kind", "") == "own-client" and on_host(m, point):
        return True
    if getattr(getattr(m, "models", None), "protocol", "") == "none":
        return False
    return getattr(point, "model", None) is not False


# Returns: The working-copy mode of entry point ``point`` (an EntryPoint, or its id) of manifest
#   ``m``: its own (EntryPoint.workspace), else its entry's (sandbox.workspace).
def workspace_of(m, point=None) -> str:
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    own = getattr(point, "workspace", "") if point is not None else ""
    return own or m.sandbox.workspace
