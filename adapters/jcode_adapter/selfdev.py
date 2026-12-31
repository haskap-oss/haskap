# adapters/jcode_adapter/selfdev.py
# Purpose: jcode working on jcode (its selfdev tool, and desktop_selfdev on Jcode Desktop), always
#   in a copy and never on the build Haskap pins:
#   * which run it is for (``kind_of``): the entry point ``selfdev``, in a copy of jcode's own
#     source at the pinned commit, or any run whose project is a checkout of jcode or of Jcode
#     Desktop, as jcode itself switches it on there;
#   * the Rust it builds with (``Tools``): the release Haskap pins, fetched the first time, and
#     this computer's C compiler, or the pinned Zig where it has none;
#   * the crates its Cargo.lock names: fetched by Haskap's sender (``crates``), in a jail of its
#     own that runs Cargo alone and reaches only the crates' registry and GitHub, into a folder
#     kept across runs, which no run can change. The run itself builds offline;
#   * the jcode it built (``use_build``): once the run is done the person is asked whether later
#     runs use it. On their yes Haskap keeps a copy, and starts it in the same sandbox and with
#     the same checks as the pinned one (``chosen``) until they forget it on jcode's Setup.
# Used by: adapters/jcode_adapter/{runner,sender}.py, tests/entries/test_jcode_selfdev.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

from adapters._shared.injail import plain_file
from adapters.jcode_adapter import asking

# In the home Haskap keeps for it: the person's own build and what is known of it, and the crates.
BUILD_DIR, BUILD, BUILD_FACTS = "own-build", "jcode", "build.json"
CARGO_DIR = "cargo"
# What a run is for, sealed from it, for its senders.
ABOUT = "selfdev.json"
RECORD = "jcode-builds.jsonl"
HOSTS = ("index.crates.io", "static.crates.io", "github.com")
CRATES_S = 1800
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
# What its agent is told: here no server of its own runs on, for a build to be loaded into.
NOTE = """

(From Haskap: you are working on {what}, in a copy at {where}. Its crates are here and Cargo works \
offline; after a change to a dependency, run `cargo fetch`.{more})"""
CLI_NOTE = (" Build with the selfdev tool's action `build`, and wait for it. There is no running "
            "server to reload: when you are done, the user is asked whether jcode's later runs use "
            "your build.")


# Returns: "cli" for a checkout of jcode, "desktop" for one of Jcode Desktop, else "" (as jcode
#   tells them: is_jcode_repo, desktop_repo_root).
def checkout(folder: Path) -> str:
    try:
        doc = tomllib.loads(plain_file.read_text(Path(folder) / "Cargo.toml", within=folder))
    except (OSError, ValueError):
        return ""
    name = (doc.get("package") or {}).get("name") if isinstance(doc.get("package"), dict) else ""
    if name == "jcode-desktop" and (Path(folder) / "crates" / "jcode-desktop-ui").is_dir():
        return "desktop"
    return "cli" if name == "jcode" and (Path(folder) / ".git").exists() else ""


# Returns: What of itself the run ``ctx`` works on: "cli", "desktop" or "". Changes it makes and a
#   build are asked of the person, so none where they cannot be.
def kind_of(ctx) -> str:
    if ctx.entry_point.id == "selfdev":
        return "cli"
    return checkout(ctx.workspace) if ctx.asks else ""


# Lays jcode's own source at the pinned commit out in the empty working folder ``workspace``.
def lay_out(ctx) -> None:
    source = _fetched(ctx.entry, "source") / "source"
    if any(Path(ctx.workspace).iterdir()):
        return          # (The same step again: it goes on with what it has.)
    shutil.copytree(source, ctx.workspace, symlinks=True, dirs_exist_ok=True)


# Returns: The folder of its optional download ``name``, fetched the first time.
def _fetched(entry, name: str) -> Path:
    from harness.entries import install

    return install.optional_ready(entry, name) or install.fetch_optional(entry, name)


# What a run on jcode itself builds with.
class Tools:

    def __init__(self, ctx, kept: Path, tools: Path, node: str, shim: Path) -> None:
        from adapters._shared import host_agents
        from harness.entries import install, source_build

        self.rust = _fetched(ctx.entry, f"rust-{install.platform_key()}") / "rust"
        self.cargo_home = Path(kept) / CARGO_DIR
        self.cargo_home.mkdir(parents=True, exist_ok=True)
        self.ro, self.env, folders = [self.rust], {}, []
        if sys.platform != "darwin" and shutil.which("cc", path="/usr/bin:/bin") is None:
            shared = Path(ctx.scratch) / "zig"
            shared.mkdir(exist_ok=True)
            folders, self.env, ro = source_build._tools(
                SimpleNamespace(toolchains=("zig", "cmake", "ninja")), shared)
            self.ro += ro
        # Its `cargo`: the pinned one, but `cargo fetch` asks Haskap, the run having no way there.
        cargo = host_agents.safe_write_program(Path(tools) / "rust" / "cargo", "\n".join([
            "#!/bin/sh", "# Written by Haskap (adapters/jcode_adapter/selfdev.py).",
            (f'if [ "$1" = fetch ]; then exec {shlex.quote(node)} '
            f'{shlex.quote(str(Path(shim) / "haskap_jcode_selfdev.mjs"))} fetch; fi'),
            f'exec {shlex.quote(str(self.rust / "bin" / "cargo"))} "$@"']) + "\n")
        self.path = [str(cargo.parent), str(self.rust / "bin"), *folders]
        self.env |= {"CARGO_HOME": str(self.cargo_home), "CARGO_NET_OFFLINE": "true",
                     # (Its build may take as long as the run.)
                     "JCODE_SELFDEV_BUILD_WAIT_SECS": str(ctx.entry_point.timeout_s),
                     "HASKAP_JCODE_BUILD": "1"}
        (Path(tools) / ABOUT).write_text(json.dumps(
            {"workspace": str(ctx.workspace), "rust": str(self.rust),
             "cargo_home": str(self.cargo_home)}) + "\n", encoding="utf-8")


# Returns: What the runner sealed for the run of sender context ``ctx``.
# Errors: ValueError for a run that is not on jcode itself.
def _about(ctx) -> dict:
    from adapters.jcode_adapter import runner

    try:
        return json.loads((ctx.folder.parent / runner.TOOLS_DIR / ABOUT).read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("this run does not work on jcode itself") from exc


# Fetches the crates the run's Cargo.lock names (the sender ``jcode-crates``). Cargo runs by itself
# in a jail with a way out to HOSTS alone, started outside the working copy, whose own Cargo
# settings (programs it would start) are so never read; it builds and runs nothing.
# Returns: {"sent", "text"}.
def crates(_req: dict, ctx) -> dict:
    from harness.entries import broker, senders

    try:
        about = _about(ctx)
    except ValueError as exc:
        return {"sent": False, "text": str(exc)}
    rust, home = Path(about["rust"]), Path(about["cargo_home"])
    way = f"http://127.0.0.1:{broker.PROXY_PORT}"
    work = ctx.work("crates")
    try:
        last, _reached = ctx.jailed(
            [str(rust / "bin" / "cargo"), "fetch", "--manifest-path",
             str(Path(about["workspace"]) / "Cargo.toml")],
            env={"HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8", "TERM": "dumb",
                 "PATH": f"{rust / 'bin'}:/usr/bin:/bin", "CARGO_HOME": str(home),
                 "RUSTC": str(rust / "bin" / "rustc"), "HTTPS_PROXY": way, "https_proxy": way,
                 "CARGO_HTTP_PROXY": way},
            ro=[rust], rw=[Path(about["workspace"]), home, work], chdir=work, hosts=HOSTS,
            timeout_s=CRATES_S)
    finally:
        senders.done(work)
    if last.get("event") == "exited" and last.get("returncode") == 0:
        return {"sent": True, "text": "Its crates are here."}
    why = str(last.get("reason") or last.get("output") or "").strip()[-1500:]
    return {"sent": False, "text": f"Cargo could not fetch the crates: {why or 'no reason given'}"}


# Returns: The file jcode published as version ``version`` in the run's scratch, open for reading.
# Errors: ValueError when there is none: never through a link its jail made.
def _built(scratch: Path, version: str) -> int:
    if not _VERSION.match(version):
        raise ValueError("it names no build")
    at = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in ("jcode", "builds", "versions", version):
            deeper = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=at)
            os.close(at)
            at = deeper
        fd = os.open(BUILD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=at)
    except OSError as exc:
        raise ValueError(f"there is no build {version}") from exc
    finally:
        os.close(at)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"there is no build {version}")
    return fd


# Asks the person whether jcode's later runs use the build this run made (the sender
# ``jcode-build``), ``req`` {"version", "changes" (what jcode's git says it changed)}, and on their
# yes keeps a copy of it (``chosen``).
# Returns: {"sent": whether it is used, "text"}.
def use_build(req: dict, ctx) -> dict:
    from adapters.jcode_adapter import runner
    from harness.entries import homes, install
    from harness.ui.words import tr

    version = str(req.get("version") or "")
    try:
        _about(ctx)
        fd = _built(ctx.folder.parent, version)
    except ValueError as exc:
        return {"sent": False, "text": f"Nothing was kept: {exc}."}
    folder = homes.home(ctx.entry.id) / runner.HOME_DIR / BUILD_DIR
    folder.mkdir(parents=True, exist_ok=True)
    coming = folder / f".coming-{os.getpid()}"
    try:
        # (Copied first, so what is asked about is what is kept.)
        digest, size = hashlib.sha256(), 0
        with open(fd, "rb") as src, open(coming, "wb") as dst:
            while block := src.read(1 << 20):
                digest.update(block)
                dst.write(block)
                size += len(block)
        tag = ctx.entry.manifest.upstream.tag
        got, why = asking.show(ctx, tr(
            "Use the jcode this run built in jcode's later runs? It takes the place of jcode {tag}, "
            "in the same sandbox and with the same checks, until you forget it on jcode's Setup.",
            tag=tag), "\n".join([
                tr("Its version: {version} ({size} MB, sha256 {sha})", version=version,
                   size=max(1, round(size / 1e6)), sha=digest.hexdigest()),
                tr("What it changed, as jcode reports it:"),
                str(req.get("changes") or "").strip() or tr("nothing listed")]),
            [tr("Use it in later runs"), tr("Keep jcode {tag}", tag=tag)])
        doc = {"version": version, "sha256": digest.hexdigest(), "size": size, "at": time.time(),
               "from": tag, "platform": install.platform_key()}
        asking.keep(ctx, RECORD, {**doc, "decision": {0: "yes", None: "unanswered"}.get(got, "no")})
        if got != 0:
            return {"sent": False, "text": f"Later runs stay on jcode {tag}" + (
                f": the user did not answer ({why})." if got is None else ".")}
        coming.chmod(0o500)
        os.replace(coming, folder / BUILD)
        runner._replace(folder / BUILD_FACTS, json.dumps(doc, indent=1) + "\n")
    finally:
        coming.unlink(missing_ok=True)
    return {"sent": True, "text": f"Later runs of jcode use its build {version}."}


# Returns: What is known of the person's own build kept under ``kept`` for this computer, or None.
#   Never one that is not what they said yes to.
def chosen(kept: Path) -> dict | None:
    from harness.entries import install

    folder = Path(kept) / BUILD_DIR
    try:
        doc = json.loads((folder / BUILD_FACTS).read_text(encoding="utf-8"))
        with open(folder / BUILD, "rb") as f:
            same = hashlib.file_digest(f, "sha256").hexdigest() == doc["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {**doc, "program": folder / BUILD} \
        if same and doc.get("platform") == install.platform_key() else None


# Goes back to the build Haskap pins.
def forget(kept: Path) -> None:
    from harness.runtime import file_lock

    file_lock.rmtree(Path(kept) / BUILD_DIR, ignore_errors=True)
