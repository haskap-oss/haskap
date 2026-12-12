# harness/local_llm/catalogue.py
# Purpose: The local model runtimes and models config/toolchains.yaml pins (section local_models), each resolved for this machine, where each is installed, and whether it is installed.
# Used by: harness.local_llm.install, .server, .hardware, .route, harness.providers.local_models
#   (a Haskap-run model's served name and family), tests/local_llm/.
#
# A runtime (llama_cpp, ollama, vllm) is installed into install_root()/local-llm-<id>-<12>/ and a
# model into install_root()/local-llm-model-<runtime>-<id>-<12>/, where the 12 hex digits begin the
# sha256 of the pins (digest(): the runtime's resolved declaration without its models and the
# words the person reads, its requirements file for vLLM, and LAYOUT; a model's source, revision,
# files or manifest, its served name, its licence and LAYOUT), so any change of a pin is a new
# folder. A folder counts only when its .haskap-sha256 marker equals that digest; the installer
# writes it last, after the folder's self-check (harness.local_llm.install). Nothing here
# downloads or runs anything.

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import toolchains

SECTION = "local_models"
PREFIX = "local-llm-"
MODEL_PREFIX = "local-llm-model-"
# Changes when an installed folder's layout changes (a new folder then).
LAYOUT = 1
# The runtimes Haskap knows how to install and run, in the order Settings lists them.
RUNTIMES = ("llama_cpp", "ollama", "vllm")
# The words about a runtime or model the person reads, which may change without installing it
# again (not in its digest).
WORDS = ("label", "summary", "best_at", "good_at", "area_words", "released", "checked")
# The folder of a model's files inside its installed folder, and of Ollama's store.
MODEL_DIR = "model"
OLLAMA_DIR = "models"
INFO = "runtime.json"
# What the idle timer is when the section names none (minutes).
IDLE_MINUTES = 15


# One pinned model of a runtime: the words the person reads, its pins and what it needs.
# files are {"path", "size", "sha256"} (a Hugging Face repository's at revision); an Ollama
# model has instead name (its library tag) and manifest ({"path" in the checkout, "size",
# "sha256"}) and size (its layers' bytes).
@dataclass(frozen=True)
class Model:
    id: str
    runtime: str
    label: str
    family: str
    licence: str
    summary: str = ""
    good_at: str = ""
    source: str = ""
    revision: str = ""
    files: tuple = ()
    name: str = ""
    manifest: dict = field(default_factory=dict)
    declared_size: int = 0
    memory_mb: int = 4096
    gpu_mb: int = 0
    context: int = 8192
    native_context: int = 0
    # vLLM only: the parsers its server reads the model's tool calls and reasoning with (its
    # --tool-call-parser and --reasoning-parser; without a tool parser vLLM returns a tool call
    # as text and a client never gets it).
    tool_parser: str = ""
    reasoning_parser: str = ""

    # Returns: The bytes its download takes.
    @property
    def size(self) -> int:
        return self.declared_size or sum(int(f.get("size") or 0) for f in self.files)

    # Returns: The name its server serves it under (and the proxy's model name): Ollama's
    #   library tag, else its id (llama.cpp's --alias, vLLM's --served-model-name).
    @property
    def served(self) -> str:
        return self.name or self.id

    # Returns: Its pins as a dict (what digest() covers).
    @property
    def pins(self) -> dict:
        return {"runtime": self.runtime, "source": self.source, "revision": self.revision,
                "files": [dict(f) for f in self.files], "name": self.name,
                "manifest": dict(self.manifest), "licence": self.licence}


# One pinned runtime: the words the person reads, how it is installed, and its models.
@dataclass(frozen=True)
class Runtime:
    id: str
    label: str
    licence: str
    version: str
    summary: str = ""
    best_at: str = ""
    source: str = ""
    url: str = ""
    size: int = 0
    sha256: str = ""
    unpack: str = ""
    binary: str = ""
    binary_sha256: str = ""
    requirements: str = ""
    download_size: int = 0
    wheel: dict = field(default_factory=dict)
    nonfree: tuple = ()
    needs: str = ""
    area: str = ""
    area_words: str = ""
    registry: str = ""
    unavailable: str = ""
    models: tuple = ()
    decl: dict = field(default_factory=dict)

    # Returns: The bytes its install downloads.
    @property
    def download_bytes(self) -> int:
        return self.download_size or self.size

    # Returns: The pinned model of that id, or None.
    def model(self, mid: str) -> Model | None:
        return next((m for m in self.models if m.id == mid), None)


# Returns: The section of config/toolchains.yaml ({} when none).
#   Inside a catalogue pin (harness.catalog.pinned) it is read once for the block, which only
#   reads it (the pickers ask for it for every model they check).
def declared() -> dict:
    from harness.catalog import pin_memo

    memo = pin_memo()
    if memo is not None and "local_llm_declared" in memo:
        return memo["local_llm_declared"]
    d = toolchains.declared().get(SECTION)
    d = d if isinstance(d, dict) else {}
    if memo is not None:
        memo["local_llm_declared"] = d
    return d


# Returns: The minutes a server may sit unused before Haskap stops it.
def idle_minutes(decl: dict | None = None) -> float:
    decl = declared() if decl is None else decl
    try:
        return max(1.0, float(decl.get("idle_minutes") or IDLE_MINUTES))
    except (TypeError, ValueError):
        return float(IDLE_MINUTES)


# Returns: The Model of one pin, or None when its pins are incomplete (a model without a
#   licence, family, memory, or files or a manifest each with path, size and sha256 is not
#   offered).
def _model(rid: str, mid: str, d: dict) -> Model | None:
    if not isinstance(d, dict) or not d.get("licence") or not d.get("family"):
        return None
    files = tuple(dict(f) for f in d.get("files") or () if isinstance(f, dict))
    manifest = d.get("manifest") if isinstance(d.get("manifest"), dict) else {}
    whole = lambda f: f.get("path") and f.get("size") and f.get("sha256")
    if rid == "ollama":
        if not whole(manifest) or not d.get("name") or not d.get("size"):
            return None
    elif not files or not all(whole(f) for f in files) or not d.get("source") \
            or not d.get("revision"):
        return None
    try:
        return Model(id=str(mid), runtime=rid, label=str(d.get("label") or mid),
                     family=str(d["family"]), licence=str(d["licence"]),
                     summary=str(d.get("summary") or ""), good_at=str(d.get("good_at") or ""),
                     source=str(d.get("source") or ""), revision=str(d.get("revision") or ""),
                     files=files, name=str(d.get("name") or ""), manifest=dict(manifest),
                     declared_size=int(d.get("size") or 0) if rid == "ollama" else 0,
                     memory_mb=int(d.get("memory_mb") or 4096), gpu_mb=int(d.get("gpu_mb") or 0),
                     context=int(d.get("context") or 8192),
                     native_context=int(d.get("native_context") or 0),
                     tool_parser=str(d.get("tool_parser") or ""),
                     reasoning_parser=str(d.get("reasoning_parser") or ""))
    except (TypeError, ValueError):
        return None


# Returns: The Runtime of one declaration, resolved for this machine (its aarch64 or darwin
#   block), or None when it is not one Haskap knows.
def _runtime(rid: str, raw: dict) -> Runtime | None:
    if rid not in RUNTIMES or not isinstance(raw, dict):
        return None
    d = toolchains.resolve(raw, toolchains.platform_tag())
    models = tuple(m for m in (_model(rid, str(k), v) for k, v in (d.get("models") or {}).items())
                   if m is not None)
    try:
        return Runtime(id=rid, label=str(d.get("label") or rid), licence=str(d.get("licence") or ""),
                       version=str(d.get("version") or ""), summary=str(d.get("summary") or ""),
                       best_at=str(d.get("best_at") or ""), source=str(d.get("source") or ""),
                       url=str(d.get("url") or ""), size=int(d.get("size") or 0),
                       sha256=str(d.get("sha256") or "").lower(), unpack=str(d.get("unpack") or ""),
                       binary=str(d.get("binary") or ""),
                       binary_sha256=str(d.get("binary_sha256") or "").lower(),
                       requirements=str(d.get("requirements") or ""),
                       download_size=int(d.get("download_size") or 0),
                       wheel=dict(d.get("wheel") or {}), nonfree=tuple(d.get("nonfree") or ()),
                       needs=str(d.get("needs") or ""), area=str(d.get("area") or ""),
                       area_words=str(d.get("area_words") or ""),
                       registry=str(d.get("registry") or "").rstrip("/"),
                       unavailable=toolchains.unavailable(d), models=models,
                       decl={k: v for k, v in d.items() if k != "models"})
    except (TypeError, ValueError):
        return None


# Returns: The pinned runtimes, in RUNTIMES' order (one Haskap does not know is left out).
def runtimes(decl: dict | None = None) -> list[Runtime]:
    decl = declared() if decl is None else decl
    raw = decl.get("runtimes") if isinstance(decl.get("runtimes"), dict) else {}
    out = [_runtime(rid, raw[rid]) for rid in RUNTIMES if rid in raw]
    return [r for r in out if r is not None]


# Returns: The pinned runtime of that id, or None.
def runtime(rid: str, decl: dict | None = None) -> Runtime | None:
    return next((r for r in runtimes(decl) if r.id == rid), None)


# Returns: The pinned model mid of runtime rid, or None.
def model(rid: str, mid: str, decl: dict | None = None) -> Model | None:
    r = runtime(rid, decl)
    return r.model(mid) if r is not None else None


# Returns: The sha256 hex digest of a runtime's pins: its resolved declaration without its
#   models and words, the requirements file it names (vLLM; an unreadable one counts as
#   empty) and LAYOUT.
def runtime_digest(r: Runtime) -> str:
    from harness.paths import harness_root

    pins = {k: v for k, v in r.decl.items() if k not in WORDS}
    h = hashlib.sha256(json.dumps({"layout": LAYOUT, "id": r.id, "pins": pins},
                                  sort_keys=True, default=str).encode())
    if r.requirements:
        try:
            h.update((harness_root() / r.requirements).read_bytes())
        except OSError:
            h.update(b"")
    return h.hexdigest()


# Returns: The sha256 hex digest of a model's pins and LAYOUT.
def model_digest(m: Model) -> str:
    return hashlib.sha256(json.dumps({"layout": LAYOUT, "id": m.id, "pins": m.pins},
                                     sort_keys=True).encode()).hexdigest()


# Returns: The folder runtime r is installed in.
def runtime_home(r: Runtime) -> Path:
    return toolchains.install_root() / f"{PREFIX}{r.id.replace('_', '-')}-{runtime_digest(r)[:12]}"


# Returns: The folder model m is installed in.
def model_home(m: Model) -> Path:
    rid = m.runtime.replace("_", "-")
    return toolchains.install_root() / f"{MODEL_PREFIX}{rid}-{m.id}-{model_digest(m)[:12]}"


# Returns: Whether folder home's marker equals digest.
def _marked(home: Path, digest: str) -> bool:
    try:
        return (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == digest
    except OSError:
        return False


# Returns: Whether runtime r is installed (its folder's marker equals its digest).
def runtime_installed(r: Runtime) -> bool:
    return _marked(runtime_home(r), runtime_digest(r))


# Returns: Whether model m is installed (its folder's marker equals its digest).
def model_installed(m: Model) -> bool:
    return _marked(model_home(m), model_digest(m))


# Returns: The program a runtime's server runs: llama-server or ollama inside its folder,
#   vLLM's environment's Python.
def program(r: Runtime, home: Path | None = None) -> Path:
    home = runtime_home(r) if home is None else home
    if r.id == "vllm":
        return home / "venv" / "bin" / "python"
    return home / r.binary


# Returns: The file a llama.cpp model's server loads (its first file), the folder of a vLLM
#   model's files, or the Ollama store a model's server reads.
def model_path(m: Model, home: Path | None = None) -> Path:
    home = model_home(m) if home is None else home
    if m.runtime == "ollama":
        return home / OLLAMA_DIR
    if m.runtime == "vllm":
        return home / MODEL_DIR
    return home / MODEL_DIR / Path(str(m.files[0]["path"])).name


# Returns: The served name's pinned model across every runtime, or None (the family of a
#   Haskap-run model is read from it: harness.providers.local_models.family).
def by_served(name: str, decl: dict | None = None) -> Model | None:
    for r in runtimes(decl):
        for m in r.models:
            if m.served == name:
                return m
    return None


# Returns: Why a licence may not be installed ("" when the licence policy allows it freely).
def licence_problem(licence: str) -> str:
    from harness.runtime import licences

    allowed = set(licences.policy().get("permissive") or ())
    if licence not in allowed:
        return (f"its licence ({licence or 'none named'}) is not one the licence policy "
                f"({licences.POLICY_FILE}) allows freely")
    return ""
