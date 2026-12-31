# harness/voice/install.py
# Purpose: Installs voice input's pinned speech engine and model into their own folder, each checked by hash, then proves it with a confined self-check.
# Used by: harness.runtime.toolchain_install (INSTALLERS["voice"]: `./setup.sh install voice`
#   once harness.install lists it), `python -m harness.voice.install`, harness.voice.choices
#   (fetch, words and CHECK_SHARE for the models one may choose), tests/voice/.
#
# The model installed with the engine is this installation's default (harness.voice.runtime
# .default_id): on a fresh computer the lightest one pinned, where one is installed the same one.
#
# What it does, in this order, in a temporary folder beside the destination: uv installs the
# engine wheels config/voice/requirements.txt pins (--require-hashes, wheels only, --no-deps)
# into engine/; each model file and the check clip are downloaded from their pinned Hugging Face
# revision (or copied from an earlier voice folder holding the same bytes), and must have the
# pinned size and sha256; harness.runtime.licences.scan checks the engine's declared licences; the
# check clip is transcribed by the confined driver (harness.voice.transcribe) and must give the
# words pinned beside it. Only then are runtime.json and the marker written and the folder
# renamed into place; the previous state stays until then. Nothing installed here updates
# itself, and nothing is downloaded when someone talks.

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from harness.runtime import file_lock, toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import CannotRun, InstallError
from harness.voice import runtime

# The share of the check clip's pinned words the self-check must hear.
CHECK_SHARE = 0.8


# Returns: The environment for uv, before subprocess_env strips the credentials at each spawn:
#   the system PATH, uv never downloading a Python.
def _env() -> dict:
    base = dict(os.environ)
    base["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"])
    base["UV_PYTHON_DOWNLOADS"] = "never"
    base.pop("VIRTUAL_ENV", None)
    return base


# Returns: The file entries to fetch: (folder, name, url, size, sha256) for each model part and
#   the check clip.
# Errors: InstallError when the section lacks a part, a size or a sha256.
def wanted(decl: dict) -> list[tuple[str, str, str, int, str]]:
    model, check = decl.get("model") or {}, decl.get("check") or {}
    files = model.get("files") or {}
    # (The check clip may be in another model's repository: runtime.with_default.)
    clips = check if check.get("source") else model
    parts = runtime.KIND_PARTS.get(str(model.get("kind") or "whisper"), ())
    out = []
    for folder, entry, repo in [*((runtime.MODEL, files.get(p), model) for p in parts),
                                (runtime.CHECK, check, clips)]:
        if not isinstance(entry, dict) or not entry.get("path") or not entry.get("sha256") \
                or not entry.get("size") or not repo.get("source") or not repo.get("revision"):
            raise InstallError("refused: config/toolchains.yaml (voice) does not pin every model "
                               "file and the check clip by path, size and sha256")
        out.append((folder, Path(str(entry["path"])).name,
                    runtime.file_url(repo, str(entry["path"])), int(entry["size"]),
                    str(entry["sha256"]).lower()))
    return out


# Returns: An earlier voice folder's copy of a file with this name, size and sha256, or None.
def _earlier_copy(folder: str, name: str, size: int, sha256: str, skip: Path) -> Path | None:
    root = toolchains.install_root()
    for home in sorted(root.glob(f"{runtime.PREFIX}*")) if root.is_dir() else []:
        f = home / folder / name
        if home != skip and f.is_file() and f.stat().st_size == size \
                and runtime.sha256_file(f) == sha256:
            return f
    return None


# Downloads url into dest, at most size bytes, hashing as it goes; progress(bytes so far), when
#   given, is called after each block.
# Errors: InstallError when the body is not size bytes or its sha256 differs (dest removed);
#   URLError and OSError propagate.
def fetch(url: str, dest: Path, size: int, sha256: str, progress=None) -> None:
    h, got = hashlib.sha256(), 0
    with urllib.request.urlopen(url, timeout=300) as resp, open(dest, "wb") as fh:
        for block in iter(lambda: resp.read(1 << 20), b""):
            got += len(block)
            if got > size:
                break
            h.update(block)
            fh.write(block)
            if progress is not None:
                progress(got)
    if got != size or h.hexdigest() != sha256:
        dest.unlink(missing_ok=True)
        raise InstallError(f"refused: {url} is not the pinned file (expected {size} bytes with "
                           f"sha256 {sha256}; got {got} bytes"
                           + ("" if got > size else f" with sha256 {h.hexdigest()}") + ")")


# Returns: The engine folder's licence problems. sherpa-onnx's own METADATA says "Apache
#   licensed, as found in the LICENSE file" rather than an identifier, so for that one
#   distribution the LICENSE file it carries must be the Apache License 2.0 text instead.
def licence_problems(engine: Path) -> list[str]:
    from harness.runtime import licences

    out = []
    for problem in licences.scan(engine):
        m = re.match(r"(sherpa_onnx-[\d.]+\.dist-info) declares the licence ", problem)
        text = engine / m.group(1) / "licenses" / "LICENSE" if m else None
        if text is not None and text.is_file() and re.match(
                r"\s*Apache License\s+Version 2\.0, January 2004", text.read_text(errors="replace", encoding="utf-8")):
            continue
        out.append(problem)
    return out


# Returns: The words of a text, lower case, without punctuation.
def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


# Returns: Whether uv's output says no wheel matches this computer.
def _no_wheel(said: str) -> bool:
    return bool(re.search(r"no wheels? (?:with|for|are)|has no (?:usable )?wheels?|"
                          r"doesn't have a .*wheel", said, re.IGNORECASE))


# Runs uv to install the wheels of ``requirements`` into ``engine`` (hash-checked, wheels only).
# --no-cache: the wheels are copied into the folder (--link-mode copy), so uv's own cache would
# keep a second copy of each outside it (about the size of the engine again).
# Returns: uv's CompletedProcess.
def _uv_install(uv: Path, engine: Path, requirements: Path, work: Path):
    return subprocess.run(
        [str(uv), "pip", "install", "--quiet", "--python", sys.executable, "--target", str(engine),
         "--link-mode", "copy", "--no-cache", "--require-hashes", "--only-binary", ":all:", "--no-deps",
         "--no-compile", "-r", str(requirements)],
        cwd=work, env=subprocess_env({**_env(), "UV_CACHE_DIR": str(work / "uv-cache")},
                                     harness_tools=False),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, check=False)


# Installs the engine wheels into home/engine with uv (hash-checked, wheels only). The pins
# (config/voice/requirements.txt) include the Smart Turn runtime (onnxruntime and numpy), whose
# wheels cover the same platform set as the speech engine's (runtime.WHEELS), so a supported
# computer gets Smart Turn with the engine; the pure-VAD fallback is for a runtime failure only.
# Returns: The engine's versions.
# Errors: CannotRun when no pinned wheel is built for this computer; InstallError when uv fails
#   otherwise (a hash mismatch included).
def _engine(uv: Path, home: Path, requirements: Path, work: Path) -> dict:
    engine = home / runtime.ENGINE
    engine.mkdir(parents=True)
    done = _uv_install(uv, engine, requirements, work)
    if done.returncode != 0:
        said = done.stderr or done.stdout
        tail = " | ".join(said.strip().splitlines()[-4:])[-600:]
        if _no_wheel(said):
            raise CannotRun("Voice input is not installed: the speech engine has no build for "
                            f"this computer ({tail})")
        raise InstallError(f"refused: installing the speech engine failed: {tail or 'no output'}")
    file_lock.rmtree(engine / "bin", ignore_errors=True)
    versions = {}
    for dist in engine.glob("*.dist-info"):
        name, _, version = dist.name.removesuffix(".dist-info").rpartition("-")
        versions[name] = version
    return versions


# Installs the declared voice input unless it is installed already.
# Inputs: progress(done_bytes), when given, is called as the model files and the check clip
#   arrive (Settings' Download of the default model, harness.voice.choices; it may raise to
#   stop the install, which then leaves nothing behind).
# Returns: A line for the person.
# Errors: CannotRun when the engine cannot run on this computer (runtime.cannot_run; nothing is
#   downloaded); InstallError when nothing is pinned, uv is missing, a wheel or file is not the pinned
#   one, the licence scan objects, or the self-check does not hear the check clip's words (then
#   nothing is installed). OSError and URLError propagate.
def install_voice(progress=None) -> str:
    from harness.paths import harness_root
    from harness.voice import transcribe

    decl = runtime.declared()
    if not decl or not decl.get("requirements"):
        raise InstallError("refused: config/toolchains.yaml pins no speech engine (voice)")
    if toolchains.unavailable(decl):
        raise InstallError(f"refused: {toolchains.unavailable(decl)}")
    files = wanted(decl)
    found = runtime.find()
    if found is not None:
        return f"Voice input is installed at {found.home}" + _pruned()
    why = runtime.cannot_run()
    if why:
        raise CannotRun(f"Voice input is not installed: {why}")
    uv = toolchains.uv()
    if uv is None and sys.platform in ("darwin", "win32"):
        # The Mac app and Windows have no ./setup.sh to install uv: the pinned one, checked by
        # its sha256.
        from harness.runtime.toolchain_install import install_uv

        print(f"    voice input: {install_uv()}", flush=True)
        uv = toolchains.uv()
    if uv is None:
        raise InstallError("refused: uv is not installed; run ./setup.sh first")
    dest = runtime.home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = runtime.digest(decl)
    total = sum(f[3] for f in files) // (1 << 20)
    print(f"    voice input: installing sherpa-onnx and {decl['model'].get('name')} "
          f"(about {total} MB; each file checked by its sha256)", flush=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".voice-") as tmp:
        home = Path(tmp) / "home"
        versions = _engine(uv, home, harness_root() / decl["requirements"], Path(tmp))
        problems = licence_problems(home / runtime.ENGINE)
        if problems:
            raise InstallError("refused: the speech engine would hold parts outside the declared "
                               "licence policy: " + "; ".join(problems[:5]))
        done = 0
        for folder, name, url, size, sha256 in files:
            (home / folder).mkdir(exist_ok=True)
            earlier = _earlier_copy(folder, name, size, sha256, dest)
            if earlier is not None:
                shutil.copyfile(earlier, home / folder / name)
            else:
                fetch(url, home / folder / name, size, sha256,
                      progress=(lambda got, b=done: progress(b + got)) if progress else None)
            done += size
            if progress is not None:
                progress(done)
        from harness.runtime import licences

        licences.write_notices(home / runtime.ENGINE)
        model = decl["model"]
        info = {"format": 1, "digest": digest, "versions": versions,
                "model": {k: model.get(k) for k in ("name", "licence", "source", "revision")},
                "check": {k: (decl.get("check") or {}).get(k) for k in ("path", "licence")}}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        said = _self_check(home, decl, transcribe)
        info["check"]["heard"] = said
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return (f"Voice input installed at {dest} (sherpa-onnx {versions.get('sherpa_onnx')}, "
            f"{model.get('name')}; wheels and model files checked against their sha256; the "
            f"check clip was heard as: {said!r})" + _pruned())


# Removes the folders of earlier pins of a model that is installed as pinned now
# (runtime.superseded; each its own engine and model), except one a process runs from.
# Returns: "; removed the earlier ..." naming them, or "".
def _pruned() -> str:
    gone = toolchains.remove_idle(runtime.superseded())
    return f"; removed the earlier folder{'s' if len(gone) > 1 else ''} {', '.join(gone)}" if gone else ""


# Transcribes the pinned check clip with the folder being installed, confined, on the pinned
#   model (never the owner's).
# Returns: What it heard.
# Errors: InstallError when it fails or hears less than CHECK_SHARE of the pinned words.
def _self_check(home: Path, decl: dict, transcribe) -> str:
    files = decl["model"]["files"]
    kind = str(decl["model"].get("kind") or "whisper")
    model = runtime.Model(name=str(decl["model"].get("name")), kind=kind,
                          memory_mb=int(decl["model"].get("memory_mb") or runtime.MEMORY_MB),
                          **{p: home / runtime.MODEL / Path(files[p]["path"]).name
                             for p in runtime.KIND_PARTS[kind]})
    clip = home / runtime.CHECK / Path(decl["check"]["path"]).name
    rt = runtime.Runtime(home=home, engine=home / runtime.ENGINE, model=model, check=clip)
    try:
        got = transcribe.transcribe(clip.read_bytes(), rt=rt, use_owner=False)
    except transcribe.VoiceError as exc:
        raise InstallError(f"refused: the speech engine's self-check failed: {exc}") from None
    want = words(str(decl["check"].get("says") or ""))
    heard = set(words(got["text"]))
    share = sum(w in heard for w in want) / max(1, len(want))
    if share < CHECK_SHARE:
        raise InstallError(f"refused: the speech engine's self-check heard {got['text']!r}, not "
                           f"the check clip's words")
    return got["text"]


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        try:
            print(install_voice())
        except InstallError as exc:
            print(exc, file=sys.stderr)
            sys.exit(1)
