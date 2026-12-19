# adapters/copilot_cli_adapter/extensions.py
# Purpose: GitHub Copilot CLI's extensions (`copilot help extensions`: an extension.mjs, .cjs or
#   .js in its own folder under a project's .github/extensions, its user folder's extensions or
#   a session's, or an installed plugin's), given in Haskap's run with every file of their code
#   checked by Haskap as it loads:
#   * Copilot CLI runs each extension in a process of its own, itself started again with its
#     package's preloads/extension_bootstrap.mjs (shim/haskap_extension_bootstrap.mjs says
#     how, checked with the pinned 1.0.119 on 2026-12-02). Its binary unpacks that package
#     (its copilot.tgz, a single-executable asset) into its cache folder at each start where no
#     unpacked copy is; for a run given its extensions Haskap unpacks it there first instead
#     (``unpack``: read from the verified binary by Haskap's own code, nothing of it run), the
#     same files, so it unpacks nothing, and the package is read-only to it (sealed; it writes
#     there only an in-use lock, which it does without);
#   * the run's folder of Haskap's own (``write_run``, read-only to the run): a stub read in
#     the bootstrap's place (LaunchPlan.swapped; for an orchestrator's hosted Copilot CLI,
#     whose orchestrator's LaunchPlan carries its agents' sealed folders but no swapped file,
#     written over the bootstrap in Haskap's own unpacked package, sealed with it), which
#     starts Haskap's bootstrap (the process confined in a Landlock domain of its own, every
#     file it loads from outside the pinned package checked, a refused one not loaded, and
#     code it builds from a string checked as it is built, eval apart:
#     shim/haskap_extension_hooks.mjs), and Haskap's copies of Copilot CLI's own bootstrap and
#     SDK resolver, unchanged, which it then runs; the SDK's joinSession is Haskap's module
#     first (shim/haskap_extension_join.mjs: the grant's variable taken out of what an
#     extension asks for, so it loads as where that variable is unset);
#   * what was checked and refused, and each extension not given the grant's variable it asked
#     for, is kept in a list in the run's scratch (``said``, for the outcome; an
#     orchestrator's, adapters/_shared/host_agents.not_given);
#   * the person's own extensions (their Copilot folder's extensions, as upstream reads them:
#     ``person_extensions``) copied into the run's, each checked as it loads as a project's.
# Used by: adapters/copilot_cli_adapter/runner.py.

from __future__ import annotations

import io
import json
import mmap
import os
import shutil
import struct
import sys
import tarfile
import uuid
from pathlib import Path

from harness.runtime import file_lock

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim"
BOOTSTRAP = "haskap_extension_bootstrap.mjs"
HOOKS = "haskap_extension_hooks.mjs"
JOIN = "haskap_extension_join.mjs"
# Its own marker of a complete unpacked package (its sea-loader's ".extraction-complete").
COMPLETE = ".extraction-complete"
# The files its loader needs in a package to take it as complete (its sea-loader's
# requiredPaths), besides the marker.
REQUIRED = ("index.js", "restart-supervisor.js", "app.js", "cli-main.js")
# Its bootstrap and SDK resolver, in its package's preloads folder.
PRELOADS = ("extension_bootstrap.mjs", "extension_sdk_resolver.mjs")
# The run's folder of Haskap's own for extensions (in its scratch, read-only to it), and the
# list of what was checked (writable: each extension's process adds to it).
RUN_DIR = "copilot-extensions"
RECORD = "copilot-extensions-checked.jsonl"
# Its single-executable asset holding its package: the asset's name as the blob keeps it (its
# length, a little-endian u64, then the name), then the asset's length and bytes.
_ASSET = struct.pack("<Q", len(b"copilot.tgz")) + b"copilot.tgz"


# Returns: (its platform, e.g. "linux-x64", its version) from the package.json beside its
#   ``binary`` (the npm package it is published in).
# Errors: ValueError when that file cannot be read as it is published.
def _platform(binary: Path) -> tuple[str, str]:
    try:
        doc = json.loads((Path(binary).parent / "package.json").read_text(encoding="utf-8"))
        return f"{doc['os'][0]}-{doc['cpu'][0]}", str(doc["version"])
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"GitHub Copilot CLI's package.json could not be read ({exc})") from exc


class _Slice(io.RawIOBase):
    # A read-only stream of ``length`` bytes of ``m`` from ``start``.

    def __init__(self, m, start: int, length: int):
        self._m, self._at, self._end = m, start, start + length

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        n = min(len(b), self._end - self._at)
        b[:n] = self._m[self._at:self._at + n]
        self._at += n
        return n


# Unpacks the package asset of the binary ``binary`` into the empty folder ``into``, as its
#   loader does: each regular file of the archive's "package/" folder at its place, its mode
#   (0755 or 0644) kept, then the marker.
# Errors: ValueError when the binary holds no one such asset, or the archive has an entry
#   outside that folder, a link or another kind of entry.
def _unpack(binary: Path, into: Path) -> None:
    with open(binary, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        at = m.find(_ASSET)
        if at < 0 or m.find(_ASSET, at + 1) >= 0:
            raise ValueError("GitHub Copilot CLI's binary holds no one package asset")
        start = at + len(_ASSET) + 8
        length = struct.unpack_from("<Q", m, at + len(_ASSET))[0]
        if m[start:start + 2] != b"\x1f\x8b" or start + length > len(m):
            raise ValueError("GitHub Copilot CLI's package asset is not a gzip archive")
        stream = io.BufferedReader(_Slice(m, start, length), buffer_size=1 << 20)
        with tarfile.open(fileobj=stream, mode="r|gz") as tar:
            for member in tar:
                parts = Path(member.name).parts
                if not parts or parts[0] != "package" or ".." in parts \
                        or Path(member.name).is_absolute():
                    raise ValueError(f"its package has an entry outside it: {member.name}")
                rel = Path(*parts[1:]) if len(parts) > 1 else Path()
                if member.isdir():
                    (into / rel).mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise ValueError(f"its package has an entry Haskap does not unpack: "
                                     f"{member.name}")
                dest = into / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(member)
                with open(dest, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                os.chmod(dest, 0o755 if member.mode & 0o111 else 0o644)
    for rel in REQUIRED:
        if not (into / rel).is_file():
            raise ValueError(f"its package has no {rel}")
    (into / COMPLETE).write_bytes(b"")


# Returns: The package of the pinned ``binary`` unpacked in its cache folder ``cache_home``
#   (COPILOT_CACHE_HOME: pkg/<platform>/<version>, where it looks for it), as its loader would
#   unpack it there (into a folder of its own first, then moved into place: on Windows tried
#   again for a moment while the virus scanner still reads what was just written, file_lock
#   .replace).
# Errors: ValueError as _unpack; OSError when the folder cannot be written.
def unpack(binary: Path, cache_home: Path) -> Path:
    platform, version = _platform(binary)
    final = Path(cache_home) / "pkg" / platform / version
    if (final / COMPLETE).is_file():
        return final
    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = final.parent / f".extracting-{version}-haskap-{uuid.uuid4().hex[:8]}"
    try:
        tmp.mkdir()
        _unpack(Path(binary), tmp)
        file_lock.replace(tmp, final)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return final


# The first line of Haskap's stub (how a package whose bootstrap is already the stub is known).
STUB_MARK = "// Haskap's stub, read by GitHub Copilot CLI in its own extension bootstrap's place"


# Returns: (the run's folder of Haskap's own, read-only to it; (the stub, the bootstrap it is
#   read as), for LaunchPlan.swapped): written in ``scratch`` for the package ``package`` (its
#   unpacked folder), ``shared`` Haskap's injail folder (its confining launcher and code
#   check), ``risk_socket`` the run's and ``withheld`` the variables no extension is asked for
#   by Haskap's joinSession (the grant's). ``in_place`` (an orchestrator's hosted Copilot CLI,
#   whose orchestrator's LaunchPlan takes its agents' sealed folders but no swapped file): the
#   stub is written over the bootstrap in Haskap's own unpacked package instead (sealed with it:
#   the same file read, by the same path), and the pair returned is None.
# Errors: ValueError when the package's bootstrap is already Haskap's stub and Haskap's copy of
#   Copilot CLI's own is not in the folder (it would import itself).
def write_run(scratch: Path, package: Path, shared: Path, risk_socket: str,
              in_place: bool = False, withheld: tuple[str, ...] = ()
              ) -> tuple[Path, tuple[Path, Path] | None]:
    folder = Path(scratch) / RUN_DIR
    boot = Path(package) / "preloads" / PRELOADS[0]
    # Copilot CLI's own bootstrap and SDK resolver, unchanged, side by side as in its package
    # (its bootstrap registers the resolver by its own folder): read from the package, or, where
    # an earlier launch of this scratch wrote the stub over its bootstrap in place, from
    # Haskap's copies of them then.
    source = folder / "upstream" if _is_stub(boot) else Path(package) / "preloads"
    try:
        kept = {name: (source / name).read_bytes() for name in PRELOADS}
    except OSError as exc:
        raise ValueError(f"GitHub Copilot CLI's extension bootstrap could not be read ({exc})"
                         ) from exc
    if any(_is_stub_text(b) for b in kept.values()):
        raise ValueError("GitHub Copilot CLI's own extension bootstrap is not in its package")
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "upstream").mkdir(parents=True)
    for name, data in kept.items():
        (folder / "upstream" / name).write_bytes(data)
    for name in (BOOTSTRAP, HOOKS, JOIN):
        shutil.copyfile(SHIM / name, folder / name)
    from adapters._shared.injail import helper_bin

    # (On Windows no launcher: its process is not started again in a domain of its own there,
    # haskap_extension_bootstrap.mjs says why; its check runs on the jail's trusted Python.)
    windows = sys.platform == "win32"
    spec = {"launcher": [] if windows else helper_bin.argv(Path(shared) / "tool_shell.py"),
            "check": str(Path(shared) / "code_check.py"), "risk_socket": risk_socket,
            "python": _python() if windows else "/usr/bin/python3",
            "hooks": str(folder / HOOKS), "upstream": str(folder / "upstream" / PRELOADS[0]),
            # Its pinned package and Haskap's own folder: the code not checked as it loads.
            "trusted": [str(package), str(folder)],
            "record": str(Path(scratch) / RECORD),
            # Haskap's joinSession, and the variables it asks for no extension.
            "join": str(folder / JOIN), "withheld": list(withheld)}
    (folder / "spec.json").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    text = (f"{STUB_MARK} for\n"
            "// this run (adapters/copilot_cli_adapter/extensions.py): Haskap's bootstrap, with the\n"
            "// run's spec.\n"
            f"import {{ start }} from {json.dumps((folder / BOOTSTRAP).as_uri())};\n"
            f"await start({json.dumps(str(folder / 'spec.json'))});\n")
    if in_place:
        # (A file of Haskap's own unpacked package, which Copilot CLI unpacks nothing over: its
        # marker is there. Its mode as its loader gives it.)
        boot.unlink()
        boot.write_text(text, encoding="utf-8")
        os.chmod(boot, 0o644)
        return folder, None
    stub = folder / "extension_bootstrap.mjs"
    stub.write_text(text, encoding="utf-8")
    return folder, (stub, boot)


# Returns: The Python Haskap's check runs on in Windows' sandbox: the jail's trusted interpreter.
def _python() -> str:
    from harness.subscription import codex_runtime

    return codex_runtime.system_python()


# Returns: Whether the file ``path`` is Haskap's stub (False when it cannot be read).
def _is_stub(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return _is_stub_text(f.read(len(STUB_MARK.encode("utf-8"))))
    except OSError:
        return False


# Returns: Whether ``data`` (a file's bytes, or its first) begins as Haskap's stub does.
def _is_stub_text(data: bytes) -> bool:
    return data.startswith(STUB_MARK.encode("utf-8"))


# Returns: The person's own Copilot CLI folder, as upstream finds it (`copilot help
#   extensions`: ~/.copilot, or $COPILOT_HOME when set). Haskap's own Copilot CLI folder (for
#   the Copilot plan's sign-in) is another (harness.paths.copilot_home).
def person_home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")


# Returns: Whether ``path`` (resolved) is ``root`` or lies under it.
def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# Copies the folder ``src`` into the new folder ``dst`` as upstream reads it: links followed
#   (each to what it leads to), each file's mode kept; a link that leads into one of ``kept``
#   (resolved paths of folders that hold credentials, or of the person's Copilot folder outside
#   its extensions), back into a folder it is in, or to something other than a file or folder,
#   is left out, said in ``said`` (``rel`` its place, for the outcome).
def _copy_folder(src: Path, dst: Path, kept: list[str], said: list[str], rel: str,
                 above: tuple[str, ...] = ()) -> None:
    here = os.path.realpath(src)
    dst.mkdir(parents=True, exist_ok=True)
    try:
        entries = sorted(os.scandir(src), key=lambda e: e.name)
    except OSError as exc:
        said.append(f"{rel} (could not be read: {exc.strerror or exc})")
        return
    for entry in entries:
        place = f"{rel}/{entry.name}"
        target = os.path.realpath(entry.path)
        if any(_within(target, k) for k in kept):
            said.append(f"{place} (it leads to {target}, which Haskap keeps out of every run)")
            continue
        try:
            if entry.is_dir():
                if target in (*above, here):
                    said.append(f"{place} (a link back into a folder it is in)")
                    continue
                _copy_folder(Path(entry.path), dst / entry.name, kept, said, place,
                             (*above, here))
            elif entry.is_file():
                shutil.copyfile(entry.path, dst / entry.name)
                os.chmod(dst / entry.name, os.stat(entry.path).st_mode & 0o755 | 0o600)
            else:
                said.append(f"{place} (neither a file nor a folder)")
        except OSError as exc:
            said.append(f"{place} (could not be read: {exc.strerror or exc})")


# Returns: (the names of the person's own extensions copied into ``into`` (the run's own
#   extensions folder, writable), what of them is not given, each said): every folder of the
#   person's extensions folder (``home``, default person_home(): its extensions), as upstream
#   lists them there, copied whole (``_copy_folder``), so each loads and is checked as it loads
#   as a project's is. What upstream does with them is unchanged (it discovers them, and turns
#   off those the person turned off: ``person_disabled``). Nothing else of the person's Copilot
#   folder is given (their sign-in, sessions, settings, approvals). A copy: what the run changes
#   or adds in its extensions folder stays in the run, never in the person's folder (where it
#   would run without Haskap afterwards).
def person_extensions(into: Path, home: Path | None = None
                      ) -> tuple[list[str], list[str]]:
    from harness.runtime import sandbox

    home = Path(home) if home is not None else person_home()
    src = home / "extensions"
    if not src.is_dir():
        return [], []
    ext_real = os.path.realpath(src)
    # Every folder that holds credentials, and the person's Copilot folder outside its
    # extensions (their sign-in, sessions, settings, approvals), are kept out.
    kept = [os.path.realpath(p) for p in sandbox.secret_paths()]
    kept += [os.path.realpath(p) for p in home.iterdir() if os.path.realpath(p) != ext_real]
    names: list[str] = []
    said: list[str] = []
    for entry in sorted(os.scandir(src), key=lambda e: e.name):
        if not entry.is_dir():
            continue
        if (Path(into) / entry.name).exists():
            said.append(f"{entry.name} (an extension of Haskap's run has that name)")
            continue
        if any(_within(os.path.realpath(entry.path), k) for k in kept):
            said.append(f"{entry.name} (it leads to {os.path.realpath(entry.path)}, which "
                        "Haskap keeps out of every run)")
            continue
        _copy_folder(Path(entry.path), Path(into) / entry.name, kept, said, entry.name)
        names.append(entry.name)
    return names, said


# Returns: The extensions the person turned off in their own settings (their Copilot folder's
#   settings.json, `extensions.disabledExtensions`, which /extensions manage saves), as upstream
#   reads them, so Haskap's settings keep them off; [] when none or unreadable. Nothing else of
#   that file is read.
def person_disabled(home: Path | None = None) -> list[str]:
    home = Path(home) if home is not None else person_home()
    try:
        doc = _jsonc((home / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    got = ((doc.get("extensions") or {}) if isinstance(doc, dict) else {})
    got = got.get("disabledExtensions") if isinstance(got, dict) else None
    return [str(x) for x in got if isinstance(x, str)] if isinstance(got, list) else []


# Returns: The JSON value of ``text``, read as Copilot CLI reads its settings (comments and
#   trailing commas allowed).
# Errors: ValueError when it is not that.
def _jsonc(text: str):
    from adapters._shared.injail import project_config

    return json.loads(project_config.strip_trailing_commas(project_config.strip_comments(text)))


# Returns: What Haskap's list in ``scratch`` says of its extensions' code (a sentence for the
#   outcome; "" when no extension loaded code): the files (and code built from a string)
#   checked and allowed, by extension, each refused, with why, each extension that asked for
#   the grant's variable and joined without it, and the person's own extensions given (and
#   what of them was not).
def said(scratch: Path) -> str:
    try:
        lines = (Path(scratch) / RECORD).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    allowed: dict[str, list[str]] = {}
    refused: list[str] = []
    withheld: dict[str, list[str]] = {}
    person: list[str] = []
    person_not: list[str] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        name, file = str(row.get("extension") or "?"), str(row.get("file") or "?")
        if "person_given" in row:
            person += [str(v) for v in row.get("person_given") or () if str(v) not in person]
            person_not += [str(v) for v in row.get("person_not_given") or ()
                           if str(v) not in person_not]
        elif isinstance(row.get("withheld"), list):
            got = withheld.setdefault(name, [])
            got += [str(v) for v in row["withheld"] if str(v) not in got]
        elif row.get("allowed"):
            allowed.setdefault(name, [])
            if file not in allowed[name]:
                allowed[name].append(file)
        else:
            why = str(row.get("reason") or "no reason given")
            item = f"{file} (of its extension {name}: {why})"
            if item not in refused:
                refused.append(item)
    out = ""
    if person:
        out += (" The person's own extensions (their Copilot folder's), given as copies: "
                + ", ".join(person) + ".")
    if person_not:
        out += " Of the person's own extensions, not given: " + "; ".join(person_not) + "."
    if allowed:
        out += " Its extensions' code, checked by Haskap as it loaded: " + "; ".join(
            f"{n}: {', '.join(fs)}" for n, fs in allowed.items()) + "."
    if refused:
        out += (" Refused by Haskap's safety check, so not loaded (its extension then does not "
                "run): " + "; ".join(refused) + ".")
    if withheld:
        out += (" Its extensions that asked for the grant's variable, joined without it (as "
                "where it is unset; no extension is given Haskap's grant): " + "; ".join(
                    f"{n} ({', '.join(vs)})" for n, vs in withheld.items()) + ".")
    return out


# Returns: The extensions Copilot CLI reported failed to load, from its JSON events ``seen``
#   (its last session.extensions_loaded event), as a sentence for the outcome ("" for none):
#   one Haskap's check refused a file of, one denied a sensitive variable (the grant's) by its
#   rule, one that failed of itself.
def failed(seen: list[dict]) -> str:
    loaded = [e for e in seen if e.get("type") == "session.extensions_loaded"]
    if not loaded:
        return ""
    names = [str(x.get("name") or x.get("id") or "?")
             for x in ((loaded[-1].get("data") or {}).get("extensions") or [])
             if isinstance(x, dict) and x.get("status") == "failed"]
    return (" Its extensions that did not load (a file Haskap's check refused, a request for "
            "the grant's variable denied, or a failure of their own): " + ", ".join(names)
            + ".") if names else ""

