# tests/entries/test_scientific_skills.py
# Purpose: Checks the Scientific Skills pack (K-Dense's scientific-agent-skills, 174 of 177 kept: the three with licences that are not free are not imported):
#   all 174 offered (its OpenRouter, OpenAI and Anthropic calls through the proxy, its services
#   on the person's connected accounts, its project images on the container daemon, its JVM,
#   Node and command-line tools pinned, autoskill's local servers on this computer reached
#   from its host's jail), every offered
#   skill's licence open; its scientific Python hash-locked from wheels with PyTorch the CPU-only build and no
#   CUDA; its public databases through the public-web way out; and, where it is installed, the
#   real jail: every module the offered skills' scripts import loads from the pinned
#   environment (but the clients of services that need a key, and one for a model's
#   weights), a few skills' own work runs offline (RDKit, scanpy, Astropy, the exploratory
#   data checker), its public-database client reads a stand-in site through the way out, and a
#   connected account's key reaches its jail. The service SDKs its skills install are pinned in
#   hash-locked environments of their own (install.environments), installed with it: none is
#   fetched from a package index while it runs (uv and pip offline in its jail), and its brief
#   names each skill's environment.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import pytest

from adapters._shared.injail import unix_client
from harness.entries import broker, install, packs, registry
from harness.runtime import winsock_unix
from tests.support.sources import assert_source

# Modules the offered skills' scripts import that the main environment and its extras layer
# do not hold: Selenium (etetoolkit's rendering), transformers (deepchem's transfer learning
# from a hosted model) and scholarly (citation-management's Google Scholar search), the last
# two each in an environment of its own.
NOT_INSTALLED = {"selenium", "transformers", "scholarly",
                 # The service clients its account skills use, each in its own environment
                 # (install.environments), as their own instructions make one.
                 "alphagenome", "grpc", "exa_py", "waypoint_bio"}

# The environment each skill that installs its own packages runs them from, and a module each
# one must hold (SKILL.md's own pins, envs/<name>.in).
# (rowan and deepspot-m: two of its non-free parts' environments.)
SERVICE_ENVS = {"adaptyv": ("adaptyv", "adaptyv"), "alphagenome": ("alphagenome", "alphagenome"),
                "rowan": ("rowan", "rowan"), "deepspot-m": ("deepspot", "deepspotm"),
                "benchling-integration": ("benchling", "benchling_sdk"),
                "dnanexus-integration": ("dnanexus", "dxpy"), "esm": ("esm", "esm"),
                "exa-search": ("exa", "exa_py"), "hypogenic": ("hypogenic", "hypogenic"),
                "lamindb": ("lamindb", "lamindb"), "modal": ("modal", "modal"),
                "paperclip": ("paperclip", "gxl_paperclip"), "pyzotero": ("pyzotero", "pyzotero"),
                "tamarind": ("tamarind", "tamarind"),
                "transformers": ("transformers", "transformers"),
                "waypoint-bio": ("waypoint", "waypoint_bio"),
                "hugging-science": ("transformers", "gradio_client"),
                "cirq": ("cirq-google", "cirq_google"),
                "pennylane": ("pennylane", "pennylane_qiskit"),
                "citation-management": ("scholarly", "scholarly"),
                # The skills whose packages are only source or need another NumPy, PyTorch or
                # Python: each on its own environment.
                "13c-metabolic-flux": ("mfa", "mfapy"), "deeptools": ("deeptools", "deeptools"),
                "etetoolkit": ("ete", "ete4"), "flowkit": ("flowkit", "flowkit"),
                "histolab": ("histolab", "histolab"),
                "opentrons-integration": ("opentrons", "opentrons"),
                "phylogenetics": ("phylo", "ete3"), "pyhealth": ("pyhealth", "pyhealth"),
                "pytdc": ("pytdc", "tdc"), "scvelo": ("velocity", "scvelo"),
                "scvi-tools": ("scvi", "scvi"), "tellurium": ("tellurium", "tellurium"),
                "torchdrug": ("torchdrug", "torchdrug"), "vaex": ("vaex", "vaex"),
                "datalad": ("datalad", "datalad"), "timesfm-forecasting": ("timesfm", "timesfm"),
                # Offered since: each on its own environment (envs/<name>.in).
                "mageck": ("mageck", "mageck"), "pathml": ("pathml", "pathml"),
                "pufferlib": ("pufferlib", "pufferlib"),
                "omero-integration": ("omero", "omero.gateway"),
                "tiledbvcf": ("tiledb", "tiledb.cloud"),
                "diffdock": ("diffdock", "torch_geometric"),
                "latchbio-integration": ("latch", "latch"), "nextflow": ("nfcore", "nf_core"),
                "autoskill": ("autoskill", "sentence_transformers")}
# Its layer of optional plugins over the main environment, and modules the main python3 then
# imports from it.
EXTRAS = ("qiskit_ibm_runtime", "qiskit_algorithms", "qiskit_machine_learning", "qiskit_nature",
          "qiskit_optimization", "docplex", "qiskit_addon_cutting", "qiskit_addon_sqd",
          "cirq_ionq", "cirq_aqt", "cirq_pasqal", "qutip_qip", "qutip_qtrl", "bbknn", "annoy",
          "tiledbsoma_ml", "bidscoin", "dcm2bids", "heudiconv", "kilosort", "mountainsort5",
          "isosplit6", "ibllib", "bombcell", "skops", "pylibjpeg", "pingouin", "lifelines",
          "pystac_client", "planetary_computer", "odc.stac", "momepy", "gensim", "captum",
          "mlflow", "sb3_contrib", "mp_api", "invoke")


# The packages of its main environment on Linux x86-64 alone (requirements.in: no Linux arm64
# wheel of them, or of what they need).
X64_ONLY_PACKAGES = {"pybigwig", "primer3-py", "pyopenms", "hdbscan", "scikit-survival", "openmm",
                     "geniml", "gtars", "bioservices", "pycalphad", "pybamm", "neuroconv"}


# Its main environment's packages left out on Windows x64 (requirements.in: no Windows build of
# them, or of what they need), and the skills that need them, or another environment, program or
# image with no Windows build, offered elsewhere alone (the top of its manifest says why).
WINDOWS_OFF_PACKAGES = {"pysam", "pybigwig", "cellxgene-census", "tiledbsoma", "geniml"}
WINDOWS_OFF_SKILLS = {"pysam", "cellxgene-census", "geniml", "deeptools", "pytdc",
                      "omero-integration", "diffdock", "pufferlib", "relion", "mageck", "pathml",
                      "nextflow", "pacsomatic", "qiime2-amplicon", "cellprofiler", "tiledbvcf"}


# Returns: {package: its pin line} of hash-locked lockfile ``text`` on ``platform`` (its markers
#   evaluated as on that platform's Python 3.12: "linux-x64", "linux-arm64" or "windows-x64");
#   a package pinned twice there fails.
def _pins_for(text: str, platform: str) -> dict[str, str]:
    from packaging.markers import Marker

    if platform == "windows-x64":
        env = {"sys_platform": "win32", "platform_machine": "AMD64", "python_version": "3.12",
               "python_full_version": "3.12.0", "platform_system": "Windows",
               "implementation_name": "cpython", "os_name": "nt"}
    else:
        env = {"sys_platform": platform.split("-")[0],
               "platform_machine": {"x64": "x86_64", "arm64": "aarch64"}[platform.split("-")[1]],
               "python_version": "3.12", "python_full_version": "3.12.0",
               "platform_system": "Linux", "implementation_name": "cpython", "os_name": "posix"}
    out: dict[str, str] = {}
    for ln in text.splitlines():
        if not ln or ln[0].isspace() or ln[0] == "#":
            continue
        head, _, mark = ln.rstrip(" \\").partition(" ; ")
        if mark and not Marker(mark).evaluate(env):
            continue
        name = re.split(r"==| @ ", head)[0].lower()
        assert name not in out, (platform, name)
        out[name] = head
    return out


def _entry() -> registry.Entry:
    e = registry.get("scientific-skills")
    assert e is not None
    return e


def test_every_account_free_skill_is_offered_and_each_left_out_says_why():
    e = _entry()
    m = e.manifest
    assert_source(e)
    assert packs.problems(e) == []
    offered = {s.name for s in m.pack.skills}
    kept = {p.name for p in (e.source_dir / "skills").iterdir() if p.is_dir()}
    # Every skill but the three not free is kept; those not offered are each named in its
    # manifest with the reason. The three not free are not in its main copy at all: each is a
    # non-free part of it, offered from its own copy (tests/entries/test_nonfree_science_skills.py).
    parts = {"rowan", "what-if-oracle", "deepspot-m"}
    assert len(kept) == 174 and offered == kept | parts
    assert not kept & parts and set(m.nonfree_parts) == parts
    assert {s.name for s in m.pack.skills if s.part} == parts
    header = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    for name in kept - offered:
        assert f"# * {name}:" in header or f" {name}," in header or f", {name}:" in header, name
    # Those that ask OpenRouter themselves go through the proxy on the run's grant.
    assert {"generate-image", "infographics", "research-lookup"} <= offered
    assert m.pack.intercept == ("openrouter.ai", "api.openai.com", "api.anthropic.com")
    assert [r.provider for r in m.pack.tool_routes] == ["openrouter", "openai", "anthropic"]
    # Its services' skills, each on the person's account connected in its Setup; those that
    # spend or order act in the world.
    from harness.entries import accounts

    assert set(m.accounts) <= set(accounts.ACCOUNTS) and len(m.accounts) == 25
    risk = {s.name: s.risk for s in m.pack.skills}
    for name in ("adaptyv", "benchling-integration", "esm", "pyzotero", "alphagenome",
                 "hugging-science", "transformers", "arbor", "hypogenic", "optimize-for-gpu"):
        assert name in offered, name
    assert {n for n, r in risk.items() if r == "R3"} == {"adaptyv", "modal",
                                                       "dnanexus-integration", "tamarind",
                                                       "latchbio-integration", "rowan"}
    assert m.pack.tools["uv"] == "uv/uv" and m.compute.gpu == "optional"
    # Nothing from a package index while it runs: its packages are installed with it.
    assert {m.pack.env[k] for k in ("UV_OFFLINE", "UV_NO_INDEX", "PIP_NO_INDEX")} == {"1"}
    for part in parts:
        assert f" {part}" in header, part
    # Every offered skill's own licence (its front matter) is an open one, but its non-free
    # parts'.
    for s in (s for s in m.pack.skills if not s.part):
        front = (e.source_dir / s.path / "SKILL.md").read_text(encoding="utf-8")[:3000]
        lic = re.search(r"^license:\s*(.*)$", front, re.MULTILINE)
        assert lic is None or not re.search(r"(?i)noncommercial|NC-SA|proprietary",
                                            lic.group(1)), s.name
    assert m.network.web == "public" and m.network.hosts == ()
    assert m.risk.tier == "R3"


def test_its_environment_is_hash_locked_wheels_with_cpu_torch():
    lock = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    pins = [ln for ln in lock.splitlines() if ln and not ln[0].isspace() and ln[0] != "#"]
    assert all(("==" in ln or " @ https://download-r2.pytorch.org/whl/cpu/" in ln)
               and ln.rstrip().endswith("\\") for ln in pins)
    # Each platform's pins, a package once each (scripts/merge_locks.py's markers).
    x64, arm = _pins_for(lock, "linux-x64"), _pins_for(lock, "linux-arm64")
    assert len(x64) > 400 and len(arm) > 350
    for names in (x64, arm):
        assert not any(n.startswith(("nvidia-", "triton", "jax-cuda")) for n in names), names
        for need in ("rdkit", "scanpy", "astropy", "biopython", "pymatgen", "qiskit", "pymc",
                     "torch", "torch-geometric", "cantera"):
            assert need in names, need
        assert not set(names) & NOT_INSTALLED
    assert {"pyopenms", "openmm"} <= set(x64)
    # PyTorch is each platform's own CPU build; what has no Linux arm64 wheel is Linux
    # x86-64's alone (requirements.in), and the skills that need it are offered there alone.
    assert "x86_64" in x64["torch"] and "aarch64" in arm["torch"] and "aarch64" in arm["torchvision"]
    assert X64_ONLY_PACKAGES <= set(x64) and not X64_ONLY_PACKAGES & set(arm)
    # And Windows x64's own pins (scripts/merge_locks.py --onto): its PyTorch the CPU-only
    # Windows build; what has a Windows wheel there too, what has none left out.
    win = _pins_for(lock, "windows-x64")
    assert len(win) > 400 and not set(win) & NOT_INSTALLED
    assert not any(n.startswith(("nvidia-", "triton", "jax-cuda")) for n in win), win
    for need in ("rdkit", "scanpy", "astropy", "biopython", "pymatgen", "qiskit", "pymc",
                 "torch", "torch-geometric", "cantera"):
        assert need in win, need
    assert "win_amd64" in win["torch"] and "+cpu" in win["torch"].replace("%2B", "+")
    assert "win_amd64" in win["torchvision"]
    assert not WINDOWS_OFF_PACKAGES & set(win)
    assert X64_ONLY_PACKAGES - WINDOWS_OFF_PACKAGES <= set(win)


# Each service SDK a skill installs is in a hash-locked environment of its own, at its
# SKILL.md's pin; a package published only as source is built from its archive by sha256, and
# the brief tells the host which environment each skill uses instead of installing anything.
def test_its_service_sdks_are_hash_locked_environments_installed_with_it():
    e = _entry()
    envs = e.manifest.install.environments
    # extras: a layer of the main environment; diffdock-cuda: DiffDock's ESMFold path on an
    # NVIDIA GPU (tests/entries/test_cuda_toolchain.py); the last four: command lines and R's
    # converter's Python (tests/entries/test_scientific_skills_programs.py).
    assert {name for name, _mod in SERVICE_ENVS.values()} | {
        "extras", "diffdock-cuda", "parallel", "arbor", "multiqc", "zellkonverter"} == set(envs)
    assert envs["extras"].layered and not any(e.layered for n, e in envs.items()
                                              if n != "extras")
    for name, env in envs.items():
        text = (e.adapter_dir / env.lockfile).read_text(encoding="utf-8")
        pins = [ln for ln in text.splitlines() if ln and not ln[0].isspace() and ln[0] != "#"]
        assert pins and all(("==" in ln or " @ https://download-r2.pytorch.org/whl/cpu/" in ln
                             or (name == "diffdock-cuda"
                                 and " @ https://download-r2.pytorch.org/whl/cu117/" in ln)
                             or " @ https://data.pyg.org/whl/" in ln)
                            and ln.rstrip().endswith("\\") for ln in pins), name
        assert "--hash=sha256:" in text, name
        if env.builds:
            from harness.entries import py_source_build

            assert py_source_build.read_builds(e.adapter_dir / env.builds), name
    pins = {n: (e.adapter_dir / envs[n].lockfile).read_text(encoding="utf-8") for n in envs}
    assert "\nbenchling-sdk==1.25.0 " in pins["benchling"]
    assert "\nmodal==1.6.0 " in pins["modal"] and "\nhypogenic==0.3.5 " in pins["hypogenic"]
    assert "\nlamindb==2.10.0 " in pins["lamindb"] and "\nesm==3.4.1.post1 " in pins["esm"]
    assert "\ntransformers==5.18.0 " in pins["transformers"]
    assert "\nwaypoint-bio==1.0.2 " in pins["waypoint"]
    assert "dxpy-0.415.0.tar.gz" in (e.adapter_dir / envs["dnanexus"].builds).read_text(encoding="utf-8")
    assert "cdf207819ed5a58e0c127453626d2bce125c8064" in (
        e.adapter_dir / envs["adaptyv"].builds).read_text(encoding="utf-8")
    brief = (e.adapter_dir / e.manifest.pack.brief).read_text(encoding="utf-8")
    assert "uv pip install --python python3 --target" not in brief
    for skill, (name, _mod) in SERVICE_ENVS.items():
        assert f"| {skill} | `{{install}}/envs/{name}/{{bin}}/" in brief, skill


# The model weights a skill's own code loads are pinned by sha256 from their official source
# and installed with it (TimesFM 2.5 and 3.0, at the revisions its SKILL.md names), and the
# brief loads them from the installation, so nothing unpinned is downloaded while it runs.
def test_its_skills_model_weights_are_pinned_and_installed():
    e = _entry()
    data = {d.to: d for d in e.manifest.install.data}
    for name, rev in (("timesfm-2.5-200m-pytorch", "1d952420fba87f3c6dee4f240de0f1a0fbc790e3"),
                      ("timesfm-3.0-pytorch", "43046b85ec22d584a13f8098c2ed39c889e129c2")):
        for f in ("config.json", "model.safetensors"):
            d = data[f"models/{name}/{f}"]
            assert d.url == f"https://huggingface.co/google/{name}/resolve/{rev}/{f}"
            assert d.size and len(d.sha256) == 64
    # autoskill's embedding model, at its repository's commit.
    rev = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    for f in ("model.safetensors", "modules.json", "1_Pooling/config.json", "tokenizer.json"):
        d = data[f"models/all-MiniLM-L6-v2/{f}"]
        assert d.url == ("https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/"
                         f"resolve/{rev}/{f}") and d.size and len(d.sha256) == 64
    brief = (e.adapter_dir / e.manifest.pack.brief).read_text(encoding="utf-8")
    assert "{install}/models/timesfm-2.5-200m-pytorch" in brief
    assert "{install}/models/all-MiniLM-L6-v2" in brief
    inst = install.installed(e)
    if inst is not None:
        for to, d in data.items():
            if d.unpack == "file":
                assert (inst / to).stat().st_size == d.size, to


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_entry()) is not None and _bwrap_works()


# Returns: The third-party modules the offered skills' scripts import (not the standard
#   library's, nor a script's own neighbours), with NOT_INSTALLED left out.
def _imports() -> set[str]:
    e = _entry()
    found: set[str] = set()
    for s in e.manifest.pack.skills:
        if s.name in SERVICE_ENVS or not packs.offered_here(e.manifest, s):
            # Its scripts run on its own environment, checked in its jail below (or it is not
            # offered on this computer).
            continue
        folder = e.source_dir / s.path
        local = {p.stem for p in folder.rglob("*.py")} | {p.name for p in folder.rglob("*")
                                                          if p.is_dir()}
        for py in folder.rglob("*.py"):
            try:
                tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module] if isinstance(node, ast.ImportFrom)
                         and node.module and not node.level else [])
                for n in names:
                    top = n.split(".")[0]
                    if top not in sys.stdlib_module_names and top not in local:
                        found.add(top)
    return found - NOT_INSTALLED - {"__future__"}


# Returns: The relay browser the broker gives the pack's host for launch ``req`` (the pack's
#   browser need), started, its record and downloads in ``run``; the caller closes it.
def _pack_browser(b: broker.Broker, req: dict, run: Path):
    req["browser"] = {"record": str(run / "browser.jsonl"),
                      "downloads": str(run / "browser-downloads")}
    (run / "browser-downloads").mkdir(parents=True, exist_ok=True)
    browser = b.browser_for(req)
    assert browser is not None, "the pack's host was not given its browser"
    return browser.start()


# Runs ``code`` with the pack's Python in its host's real jail (offline), in ``ws``.
def _jailed_python(tmp_path: Path, code: str, timeout: int = 900, ro: tuple = ()):
    import tempfile

    from harness.runtime.run_env import subprocess_env

    run = tmp_path / "run"
    ptmp = Path(tempfile.mkdtemp(prefix="hxsp-", dir="/tmp"))
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "probe.py").write_text(code, encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "scientific-skills", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", "python3 probe.py"],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [str(p) for p in ro], "rw": [str(ws)]}}
    browser = _pack_browser(b, req, run)
    try:
        cmd, env, tok = b.command(req, browser=browser)
        return subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        browser.close()
        # Ends the container service the pack's jail was given.
        b.stop()
        relay.close()
        import shutil

        shutil.rmtree(ptmp, ignore_errors=True)


@pytest.mark.skipif(not _ready(), reason="Scientific Skills is not installed, or no sandbox")
def test_every_module_its_skills_import_loads_in_its_jail(tmp_path):
    mods = sorted(_imports())
    assert {"rdkit", "scanpy", "Bio", "pymatgen", "torch"} <= set(mods)
    code = ("import importlib, json, sys\nbad = {}\n"
            f"for m in {mods!r}:\n"
            "    try:\n        importlib.import_module(m)\n"
            "    except Exception as e:\n        bad[m] = f'{type(e).__name__}: {e}'[:200]\n"
            "print(json.dumps({'bad': bad, 'python': sys.executable}))\n")
    proc = _jailed_python(tmp_path, code)
    assert proc.returncode == 0, proc.stderr[-3000:]
    import json

    out = json.loads(proc.stdout.strip().splitlines()[-1])
    python = Path(out["python"])
    assert python.parent.name == ("Scripts" if sys.platform == "win32" else "bin") \
        and python.parent.parent.name == "venv", out["python"]
    assert out["bad"] == {}, out["bad"]


@pytest.mark.skipif(not _ready(), reason="Scientific Skills is not installed, or no sandbox")
def test_its_skills_work_offline_in_its_jail(tmp_path):
    eda = _entry().source_dir / "skills" / "exploratory-data-analysis" / "scripts"
    code = f'''
import json, subprocess, sys
import numpy as np, anndata, scanpy as sc, torch
from rdkit import Chem
from rdkit.Chem import Descriptors
from astropy import units as u
caffeine = Chem.MolFromSmiles("CN1C=NC2=C1C(=O)N(C(=O)N2C)C")
a = anndata.AnnData(np.random.default_rng(0).poisson(1.0, (60, 30)).astype("float32"))
sc.pp.normalize_total(a); sc.pp.log1p(a); sc.pp.pca(a, n_comps=5)
open("table.csv", "w").write("plant,yield\\nAurora,4.1\\nBorealis,3.2\\n")
eda = subprocess.run([sys.executable, "{eda}/" + sorted(p for p in __import__("os").listdir("{eda}") if p.endswith(".py") and not p.startswith("_"))[0], "--help"], capture_output=True, text=True)
print(json.dumps({{"mw": round(Descriptors.MolWt(caffeine), 2), "pcs": a.obsm["X_pca"].shape[1],
                  "km": bool((1 * u.au).to(u.km).value > 1e8), "cuda": torch.cuda.is_available(),
                  "eda": eda.returncode}}))
'''
    proc = _jailed_python(tmp_path, code, ro=(eda.parent,))
    assert proc.returncode == 0, proc.stderr[-3000:]
    import json

    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out == {"mw": 194.19, "pcs": 5, "km": True, "cuda": False, "eda": 0}, out


# The real broker and jail, its host's way out the public web (as a run makes it for this
# pack): its Python reads a public database (EBI's ontology service, standing in over TLS at a
# public-looking address) through the way out, which records the connection.
@pytest.mark.skipif(not _ready(), reason="Scientific Skills is not installed, or no sandbox")
def test_its_public_databases_are_read_through_the_public_web_way_out(tmp_path, monkeypatch):
    import json
    import socket
    import tempfile

    from harness.entries import way_out
    from harness.runtime import browser_gate
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_blender_mcp_adapter import _PolyHavenHost, _stand_in_certs

    name, addr = "www.ebi.ac.uk", "93.184.215.14"
    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ca, leaf, key = _stand_in_certs(name)
    for f, b in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (ws / f).write_bytes(b)
    site = _PolyHavenHost(ws / "leaf.pem", ws / "leaf.key", {
        "/ols4/api/ontologies/go": ("application/json",
                                    json.dumps({"ontologyId": "go"}).encode())})
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host == name:
            return ((socket.AF_INET, (addr, port)),), ""
        if host == addr:
            return ((socket.AF_INET, ("127.0.0.1", site.port)),), ""
        return real(host, port, local=False)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    (ws / "probe.py").write_text(
        "import requests\n"
        f"r = requests.get('https://{name}/ols4/api/ontologies/go', timeout=30)\n"
        "print(r.json()['ontologyId'])\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir="/tmp"))
    gate = way_out.HostsGate((), parent=ptmp, record=run / way_out.RECORD,
                             entry_id="claude-code", web=True, web_limit=10, local=False)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "scientific-skills",
           "proxy_socket": "/tmp/" + gate.path.relative_to(ptmp).as_posix(),
           "plan": {"argv": ["/bin/sh", "-c", "python3 probe.py"],
                    "env": {"HOME": str(ws), "REQUESTS_CA_BUNDLE": str(ws / "ca.pem")},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    browser = _pack_browser(b, req, run)
    try:
        cmd, env, tok = b.command(req, browser=browser)
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=180, check=False)
    finally:
        browser.close()
        b.stop()
        gate.close()
        site.close()
        import shutil

        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0 and proc.stdout.strip() == "go", (proc.stdout, proc.stderr)
    rows = way_out.rows(run)
    assert [r["target"] for r in rows if r["allowed"]] == [f"{name} ({addr}):443"], rows


# The real jail, offline: a connected account's key reaches the host's jail under the variable
# its skill reads (beside the environment, as a grant token does); every service skill's own
# environment loads its SDK there; and uv runs from PATH, offline.
@pytest.mark.skipif(not _ready(), reason="Scientific Skills is not installed, or no sandbox")
def test_a_connected_account_and_its_service_environments_reach_its_jail(tmp_path, monkeypatch):
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda m: {"BENCHLING_API_KEY": "bk-test-key"})
    e = _entry()
    inst = install.installed(e)
    # The environments of the skills offered on this computer, each by its own interpreter.
    here = {s.name for s in e.manifest.pack.skills if packs.offered_here(e.manifest, s)}
    pairs = sorted({v for k, v in SERVICE_ENVS.items() if k in here})
    pythons = {name: str(install.venv_python(inst / "envs" / name)) for name, _mod in pairs}
    extras = [m for m in EXTRAS if not (sys.platform == "win32" and m == "tiledbsoma_ml")]
    code = ("import os, subprocess\n"
            "print('key=' + os.environ.get('BENCHLING_API_KEY', ''))\n"
            "print(subprocess.run(['uv', '--version'], capture_output=True, text=True)"
            ".stdout.strip())\n"
            "print('offline=' + os.environ.get('UV_OFFLINE', ''))\n"
            f"for name, mod in {pairs!r}:\n"
            f"    py = {pythons!r}[name]\n"
            "    r = subprocess.run([py, '-c', 'import ' + mod], capture_output=True, text=True)\n"
            "    print(name, 'ok' if r.returncode == 0 else 'bad ' + r.stderr[-1500:].replace(chr(10), ' | '))\n"
            f"for mod in {extras!r}:\n"
            "    r = subprocess.run(['python3', '-c', 'import ' + mod], capture_output=True,\n"
            "                       text=True)\n"
            "    print('extra', mod, 'ok' if r.returncode == 0 else 'bad ' + r.stderr[-1500:].replace(chr(10), ' | '))\n")
    proc = _jailed_python(tmp_path, code)
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert "key=bk-test-key" in proc.stdout and "uv 0.12.23" in proc.stdout
    assert "offline=1" in proc.stdout
    for name, _mod in pairs:
        assert f"{name} ok" in proc.stdout, proc.stdout
    for mod in extras:
        assert f"extra {mod} ok" in proc.stdout, proc.stdout


# The programs the skills offered since run are pinned by sha256 from their projects' own
# releases (the JDK, Nextflow and nf-test, pz, Node with Pi's lock, bcftools built from its
# archive on Zig and Make, OMERO.java), given to its host on its PATH; their containers run
# on Haskap's container daemon, and paperzilla's sign-in is its own account folder.
def test_the_programs_its_later_skills_run_are_pinned():
    m = _entry().manifest
    extra = {d.to: d for d in m.install.extra["linux-x64"]}
    for to, start in (("jdk", "https://github.com/adoptium/temurin17-binaries/"),
                      ("nextflow/nextflow", "https://github.com/nextflow-io/nextflow/releases/"),
                      ("nf-test", "https://github.com/askimed/nf-test/releases/"),
                      ("pz", "https://github.com/paperzilla-ai/pz/releases/"),
                      ("node", "https://nodejs.org/dist/v24.21.0/"),
                      ("bcftools-src", "https://github.com/samtools/bcftools/releases/"),
                      ("omero-java", "https://github.com/ome/openmicroscopy/releases/download/v5.6.18/"),
                      ("make", "")):
        d = extra[to]
        if to == "make":
            # conda-forge's package: one program that needs no library but glibc.
            assert re.fullmatch(r"https://conda\.anaconda\.org/conda-forge/linux-64/"
                                r"make-[\w.-]+\.conda", d.url) and d.only == ("bin/make",), d.url
        else:
            assert d.url.startswith(start), to
        assert len(d.sha256) == 64 and d.size, to
    assert extra["bcftools-src"].unpack == "tar.bz2"
    builds = {b.name: b for b in m.install.builds["linux-x64"]}
    bcf = builds["bcftools 1.24"]
    assert {"MPICH 4.3.2", "FFTW 3.3.10", "RELION 5.0.1"} <= set(builds)
    assert "relion/bin/relion_refine_mpi" in builds["RELION 5.0.1"].makes
    assert bcf.source == "bcftools-src" and bcf.toolchains == ("zig",) \
        and bcf.path == ("make/bin",) and "bcftools/bin/bcftools" in bcf.makes
    assert m.install.node_packages == "node-packages/package-lock.json"
    lock = (_entry().adapter_dir / m.install.node_packages).read_text(encoding="utf-8")
    assert '"node_modules/@earendil-works/pi-coding-agent"' in lock and '"integrity"' in lock
    t = m.pack.tools
    for plat in ("linux-x64", "linux-arm64"):
        lt = m.pack.platform_tools[plat]
        assert lt["java"] == "jdk/bin/java" and lt["nextflow"] == "nextflow/nextflow", plat
    assert t["pz"] == "pz/pz"
    for plat in ("linux-x64", "linux-arm64"):
        assert m.pack.platform_tools[plat]["bcftools"] == "bcftools/bin/bcftools", plat
    assert t["pi"].startswith("node-packages/node_modules/@earendil-works/pi-coding-agent/")
    assert m.pack.env["JAVA_HOME"] == "{install}/jdk"
    envs = m.install.environments
    assert envs["pathml"].build_path == ("jdk/bin",) and envs["mageck"].build_path == (
        "make/bin",)
    assert "container-daemon" in m.sandbox.optional_needs and "container-daemon" not in m.sandbox.needs
    assert m.pack.account is not None and m.pack.account.vendor == "Paperzilla"
    assert "PZ_TOKENS_PATH" in m.pack.account.env
    brief = (_entry().adapter_dir / m.pack.brief).read_text(encoding="utf-8")
    assert "quay.io/qiime2/qiime2:2026.7@sha256:" in brief and "cellprofiler/cellprofiler:4.2.8" \
        in brief and "tiledbvcf-py:0.40.3@sha256:" in brief
    # DiffDock's source and weights are Linux x86-64's, as its environment is.
    assert {"diffdock", "models/diffdock/v1.1",
            "models/torch/hub/checkpoints/esm2_t33_650M_UR50D.pt"} <= set(extra)
    assert not {"diffdock", "models/diffdock/v1.1"} & {d.to for d in m.install.data}


# The skills that need what is published or built for Linux x86-64 alone
# (manifest pack.skills platforms; the top of its manifest says why for each).
X64_ONLY_SKILLS = {"deeptools", "geniml", "gtars", "primer-design", "pyopenms", "scikit-survival",
                   "molecular-dynamics", "bioservices", "pycalphad", "pybamm", "nwb-conversion",
                   "umap-learn", "primekg", "diffdock", "esm", "phylogenetics", "pytdc",
                   "tellurium", "torchdrug", "omero-integration", "pufferlib", "bids",
                   "neuropixels-analysis", "relion", "tiledbvcf", "qiime2-amplicon",
                   "cellprofiler", "pacsomatic"}


# Linux arm64 as well as Linux x86-64 (and so a Mac's Linux VM): TinyTeX, its tools and its
# environments for both, but what is published for Linux x86-64 alone, which stays there; the
# skills that need that name Linux x86-64, are offered only there and are listed so on its
# page. Its non-free parts (Rowan, What-If Oracle, DeepSpot-M) run on both, as they did as
# entries of their own.
def test_it_runs_on_linux_arm64_with_the_skills_that_work_there(monkeypatch):
    e = _entry()
    m = e.manifest
    assert m.platforms == ("linux-x64", "linux-arm64", "windows-x64")
    assert m.install.programs == {"linux-arm64": "tex/bin/aarch64-linux/pdftex",
                                  "windows-x64": "tex/bin/windows/pdftex.exe"}
    assert "TinyTeX-linux-arm64-" in m.install.release["linux-arm64"].url
    arm = {d.to: d for d in m.install.extra["linux-arm64"]}
    x64 = {d.to: d for d in m.install.extra["linux-x64"]}
    # The same tools on both, each the platform's own build by its own sha256.
    for to in ("poppler", "uv", "jdk", "make", "pz", "node"):
        assert arm[to].sha256 != x64[to].sha256 and re.search(r"arm64|aarch64", arm[to].url), to
    for to in ("nextflow/nextflow", "nf-test", "bcftools-src"):
        assert arm[to] == x64[to], to
    # Poppler with every library it loads (conda-forge's packages): it starts on any Linux.
    for plat, conda in (("linux-x64", "linux-64"), ("linux-arm64", "linux-aarch64")):
        poppler = [d for d in m.install.extra[plat] if d.to == "poppler"]
        assert all(f"/conda-forge/{conda}/" in d.url and d.member for d in poppler), plat
        assert {"bin/pdftoppm", "lib/libpoppler.so.167", "lib/libstdc++.so.6"} <= {
            o for d in poppler for o in d.only}, plat
        assert m.pack.platform_tools[plat]["pdftoppm"] == "poppler/bin/pdftoppm"
        assert m.pack.env_on(plat)["FONTCONFIG_FILE"] == "/etc/fonts/fonts.conf"

    def texmf(plat):
        return sorted(d.sha256 for d in m.install.extra[plat] if d.to == "texmf-extra")

    assert texmf("linux-arm64") == texmf("linux-x64") and len(texmf("linux-x64")) == 8
    assert [b.name for b in m.install.builds["linux-arm64"]] == ["bcftools 1.24"]
    tools = m.pack.platform_tools
    tex = {k: v for k, v in tools["linux-x64"].items() if v.startswith("tex/")}
    assert len(tex) == 29 and {k: v.replace("x86_64-linux", "aarch64-linux")
                               for k, v in tex.items()} == {
        k: v for k, v in tools["linux-arm64"].items() if v.startswith("tex/")}
    assert "relion_refine_mpi" in tools["linux-x64"] and "mpirun" not in tools["linux-arm64"]
    assert not any("x86_64" in v for v in m.pack.tools.values())
    # Each environment locked for both (Linux arm64's own PyTorch), but those for Linux x86-64
    # alone (some of them Windows x64's too).
    envs = m.install.environments
    x64_envs = {n for n, env in envs.items()
                if env.platforms and "linux-arm64" not in env.platforms}
    assert x64_envs == {"deeptools", "diffdock", "diffdock-cuda", "esm", "phylo", "pytdc",
                        "tellurium", "torchdrug", "omero", "pufferlib", "zellkonverter"}
    assert all(not env.platforms or env.platforms == ("linux-x64", "linux-arm64")
               for n, env in envs.items() if n not in x64_envs)
    for name, env in envs.items():
        if name in x64_envs:
            continue
        text = (e.adapter_dir / env.lockfile).read_text()
        pins = _pins_for(text, "linux-arm64")
        assert pins and not any("x86_64" in v for v in pins.values()), name
        if "torch" in _pins_for(text, "linux-x64"):
            assert "aarch64" in pins["torch"], name
    extras = _pins_for((e.adapter_dir / envs["extras"].lockfile).read_text(), "linux-arm64")
    assert not {"bidscoin", "ibllib"} & set(extras)
    # The skills that need what is Linux x86-64's alone name it (with Windows x64 where that
    # has it too); those that need what Windows has no build of name both Linux platforms;
    # the rest name nothing.
    only = {s.name for s in m.pack.skills if s.platforms and "linux-arm64" not in s.platforms}
    assert only == X64_ONLY_SKILLS
    assert {s.platforms for s in m.pack.skills if s.platforms} == {
        ("linux-x64",), ("linux-x64", "windows-x64"), ("linux-x64", "linux-arm64")}
    for skill, (env, _mod) in SERVICE_ENVS.items():
        assert skill in only or env not in x64_envs, skill
    assert not {s.name for s in m.pack.skills if s.platforms} & {
        s.name for s in m.pack.skills if s.part}
    # Offered: every skill on Linux x86-64; on Linux arm64 and in a Mac's Linux VM, all but those.
    groups = {}
    for s in m.pack.skills:
        if s.platforms:
            groups.setdefault(s.platforms, []).append(s.name)
    for plat, everything in (("linux-x64", True), ("linux-arm64", False),
                             ("darwin-arm64", False)):
        monkeypatch.setattr(install, "platform_key", lambda p=plat: p)
        assert {s.name for s in m.pack.skills if not packs.offered_here(m, s)} == (
            set() if everything else only), plat
        here = plat.replace("darwin-", "linux-")
        assert packs.platform_skills(m) == [{"platforms": list(p), "here": here in p,
                                             "skills": names} for p, names in groups.items()]


# A skill's platforms are some of its entry's: one naming a platform its entry does not run on,
# or every one it does, is refused.
def test_a_skills_platforms_are_some_of_its_entrys():
    import yaml

    from harness.entries.manifest import EntryManifest

    data = yaml.safe_load((_entry().adapter_dir / "manifest.yaml").read_text())
    skill = next(s for s in data["pack"]["skills"] if s["name"] == "relion")
    for bad in (["darwin-arm64"], ["linux-x64", "linux-arm64", "windows-x64"],
                ["linux-x64", "linux-x64"]):
        skill["platforms"] = bad
        with pytest.raises(ValueError, match="platforms"):
            EntryManifest.model_validate(data)
    skill["platforms"] = ["linux-x64"]
    assert EntryManifest.model_validate(data).pack.skills


# The real jail, offline: the programs the later skills run start from its host's PATH (the
# JDK, Nextflow, nf-test, pz, bcftools, Pi on Node), MAGeCK's RRA is built beside it, and
# pathml's Java bridge starts the pinned JVM.
@pytest.mark.skipif(not _ready(), reason="Scientific Skills is not installed, or no sandbox")
def test_its_later_skills_programs_run_in_its_jail(tmp_path):
    inst = install.installed(_entry())
    # pz and Pi everywhere; the JDK, Nextflow, nf-test, bcftools, MAGeCK, RELION, PufferLib and
    # pathml's Java bridge on Linux alone (their skills are not offered on Windows).
    probes = {"pz": (["pz", "--version"], {}), "pi": (["pi", "--version"], {})}
    if sys.platform != "win32":
        probes.update({
            "java": (["java", "-version"], {}),
            "nextflow": (["nextflow", "-version"], {"NXF_HOME": ".nextflow",
                                                    "NXF_OFFLINE": "true"}),
            "nf-test": (["nf-test", "version"], {"NXF_HOME": ".nextflow"}),
            "bcftools": (["bcftools", "--version"], {}),
            "mageck": ([f"{inst}/envs/mageck/bin/mageck", "--version"], {}),
            "relion": (["relion_refine_mpi", "--version"], {}),
            "mpirun": (["mpirun", "-np", "2", "true"], {}),
            "puffer": ([f"{inst}/envs/pufferlib/bin/python", "-c", "import pufferlib.pufferl"],
                       {}),
            "rra": (["test", "-x", f"{inst}/envs/mageck/bin/RRA"], {}),
            "pathml": ([f"{inst}/envs/pathml/bin/python", "-c", (
                "import javabridge, bioformats, pathml; "
                "javabridge.start_vm(class_path=bioformats.JARS, run_headless=True); "
                "print('jvm', javabridge.get_env().get_version()); javabridge.kill_vm()")], {}),
        })
    code = f'''
import json, os, subprocess
def run(argv, env):
    env = {{k: (os.path.join(os.getcwd(), v) if k == "NXF_HOME" else v) for k, v in env.items()}}
    r = subprocess.run(argv, capture_output=True, text=True, timeout=600,
                       env={{**os.environ, **env}})
    return (r.returncode, (r.stdout + r.stderr)[-400:])
print(json.dumps({{k: run(*v) for k, v in {probes!r}.items()}}))
'''
    proc = _jailed_python(tmp_path, code)
    assert proc.returncode == 0, proc.stderr[-3000:]
    import json

    out = json.loads(proc.stdout.strip().splitlines()[-1])
    bad = {k: v for k, v in out.items() if v[0] != 0}
    assert bad == {}, bad
    assert "0.7.1" in out["pz"][1] and "0.99.2" in out["pi"][1]
    if sys.platform != "win32":
        assert "17.0.21" in out["java"][1] and "26.04.6" in out["nextflow"][1]
        assert "bcftools 1.24" in out["bcftools"][1] and "0.5.9.5" in out["mageck"][1]
        assert "5.0.1" in out["relion"][1]


# autoskill in its host's real jail, as a run gives it: the person's own Screenpipe (3030) and
# LM Studio (1234) on this computer (stand-ins here), each reached from the jail's loopback
# through the way out (network.local_ports: the listener in the jail, the gate allowing only
# those ports); its own environment and pinned embedding model, nothing downloaded; a draft
# proposed for the workflow it finds twice.
@pytest.mark.skipif(not _ready(), reason="Scientific Skills is not installed, or no sandbox")
def test_autoskill_reads_the_persons_local_servers_from_its_jail(tmp_path):
    import http.server
    import json
    import shutil
    import socket
    import tempfile
    import threading

    from harness.entries import run as entry_run
    from harness.entries import way_out

    for port in (3030, 1234):
        try:
            probe = socket.socket()
            probe.bind(("127.0.0.1", port))
            probe.close()
        except OSError:
            pytest.skip(f"port {port} is in use here")
    seen: list[str] = []
    base = 1_790_000_000
    rows = [{"type": "OCR", "content": {
        "timestamp": __import__("datetime").datetime.fromtimestamp(
            base + t, __import__("datetime").timezone.utc).isoformat(),
        "app_name": "ImageJ", "window_name": "Stack: cells.tif", "text": "Analyze Particles"}}
        for t in (0, 360, 3600, 3960)]

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body: dict):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            seen.append(f"{self.server.server_port} GET {self.path.split('?')[0]} "
                        f"{self.headers.get('Authorization')}")
            self._send({"data": rows, "pagination": {"total": len(rows), "offset": 0}})

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(f"{self.server.server_port} POST {self.path}")
            answer = json.dumps({"verdict": "novel", "name": "imagej-particle-counts",
                                 "skill_body": "# ImageJ particle counts\n"})
            self._send({"choices": [{"finish_reason": "stop",
                                     "message": {"content": answer}}]})

    servers = [http.server.ThreadingHTTPServer(("127.0.0.1", p), Handler) for p in (3030, 1234)]
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    e = _entry()
    inst = install.installed(e)
    model = inst / "models" / "all-MiniLM-L6-v2"
    skill = e.source_dir / "skills" / "autoskill"
    run_dir = tmp_path / "run"
    ws = run_dir / "ws"
    ws.mkdir(parents=True)
    config = (skill / "config.yaml").read_text(encoding="utf-8").replace(
        "model: sentence-transformers/all-MiniLM-L6-v2", f"model: {model}").replace(
        "local_files_only: false", "local_files_only: true")
    (ws / "config.yaml").write_text(config, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxas-", dir="/tmp"))
    services = entry_run.run_services(registry.get("claude-code").manifest, e)
    gate = way_out.HostsGate((), parent=ptmp, services=services, local=False)
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        cmd = [str(install.venv_python(inst / "envs" / "autoskill")),
               str(skill / "scripts" / "run.py"), "--start", "2026-09-21T00:00:00Z",
               "--end", "2026-09-22T00:00:00Z", "--config", str(ws / "config.yaml"),
               "--out", str(ws / "proposed"), "--skills-dir", str(e.source_dir / "skills")]
        request = {"op": "launch", "entry": "claude-code", "pack": e.id,
                   "plan": {"argv": ["/bin/sh", "-c", __import__("shlex").join(cmd)],
                            "env": {"HOME": str(ws), "TMPDIR": str(ws),
                                                 "SCREENPIPE_TOKEN": "sp-token",
                                                 "HF_HUB_OFFLINE": "1"},
                            "chdir": str(ws), "ro": [], "rw": [str(ws)]},
                   "proxy_socket": "/tmp/" + gate.path.relative_to(ptmp).as_posix(),
                   "signin": False, "risk_socket": "",
                   # Its host's run is given the pack's browser (fictiv, ginkgo-cloud-lab).
                   "browser": {"record": str(ws / "browser.jsonl"),
                               "downloads": str(ws / "browser-downloads")},
                   **entry_run.service_request(services, None)}
        got: list = []
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            type("G", (), {"extend": lambda *a, **k: None})(),
                                            "", entry_run.Controls(), 900, got.append)
    finally:
        b.stop()
        gate.close()
        for s in servers:
            s.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited" and exited["returncode"] == 0, (exited, got[-20:])
    assert seen[0] == "3030 GET /search Bearer sp-token" and "1234 POST /v1/chat/completions" in seen
    drafts = list((ws / "proposed").glob("*/new-skills/imagej-particle-counts/SKILL.md"))
    assert drafts and "ImageJ" in drafts[0].read_text(encoding="utf-8")
    report = next((ws / "proposed").glob("*/report.md")).read_text(encoding="utf-8")
    assert "verdict: **novel**" in report


# ------------------------------------------------------------------ fictiv and ginkgo-cloud-lab

SHIM = Path(__file__).resolve().parents[2] / "adapters" / \
    "scientific_skills_adapter" / "shim" / "haskap_browser_mcp.py"
BROWSER_TOOLS = ("browser_navigate", "browser_get_page_text", "browser_find", "browser_click",
                 "browser_type", "browser_select", "browser_press_key", "browser_javascript",
                 "browser_upload", "browser_screenshot", "browser_tabs", "browser_wait",
                 "browser_dialog", "browser_handover")


# Their logged-in web apps "in the user's browser" (their SKILL.md): the relay browser as the
# pack's need, its profile kept in the pack's home, its live view a preview, and the browser
# tools they ask for as the pack's MCP server, none of them run on the host; their notes and
# the brief say so, and never that the person must finish in a browser of their own.
def test_fictiv_and_ginkgo_work_the_persons_accounts_in_the_relay_browser(tmp_path):
    e = _entry()
    m = e.manifest
    assert "browser" in m.sandbox.needs and m.sandbox.home and m.sandbox.preview
    server = m.pack.mcp["browser"]
    assert server.command == "venv/bin/python"
    assert server.args == ("-I", "{adapter}/shim/haskap_browser_mcp.py")
    assert server.tools == BROWSER_TOOLS and server.code_tools == {}
    assert SHIM.is_file()
    notes = {s.name: s.note for s in m.pack.skills if s.name in ("fictiv", "ginkgo-cloud-lab")}
    for name, note in notes.items():
        assert "live view" in note and "Allow" in note and "own browser" not in note, name
    brief = packs.brief(e, tmp_path / "out") if install.installed(e) is not None else \
        (e.adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "browser_handover" in brief and "Never ask for, or type, a password" in brief
    assert "no browser holds" not in brief
    assert any("fictiv and ginkgo-cloud-lab" in r for r in m.risk.reasons)


# The server's tools are those the manifest gives its host, each with its schema.
def test_its_browser_servers_tools_are_the_ones_its_host_is_given():
    spec = __import__("importlib.util").util.spec_from_file_location("hbm", SHIM)
    mod = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert tuple(t["name"] for t in mod.TOOLS) == BROWSER_TOOLS
    assert all(t["inputSchema"]["type"] == "object" for t in mod.TOOLS)
    assert mod.VIEW_PORT == 7690 and mod.CDP.endswith(":9222")


# A run of the pack gives its host's run the relay browser (run._browser_of counts the pack's
# needs).
def test_a_run_of_it_gives_its_host_the_relay_browser(tmp_path):
    from types import SimpleNamespace

    from harness.entries import run as entry_run
    from harness.runtime import browser_relay, proxy

    host = registry.get("claude-code").manifest
    got = entry_run._browser_of(host, _entry(), SimpleNamespace(run_dir=str(tmp_path)),
                                tmp_path / "s", SimpleNamespace(),
                                proxy.ProxyState({}, generations={}), lambda e: None,
                                "scientific-skills")
    assert got is not None and got.request["record"] == str(tmp_path / browser_relay.RECORD)


# A stand-in shop: a sign-in form that sets a session cookie, a page that says whether the
# browser is signed in, and an order button.
class _Shop(__import__("http.server").server.BaseHTTPRequestHandler):
    posts: ClassVar[list] = []
    PAGES: ClassVar[dict] = {"/": "<html><head><title>Shop</title></head><body><h1>Shop</h1>"
                  "<a href=/login>Sign in</a></body></html>",
             "/login": "<html><body><form method=post action=/session><input name=user id=u>"
                       "<input type=password name=password id=pw>"
                       "<button id=go type=submit>Sign in</button></form></body></html>",
             "/session": "<html><body><h1>Signed in</h1></body></html>"}

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        body = self.PAGES.get(path, "missing")
        if path == "/" and "sid=1" in (self.headers.get("Cookie") or ""):
            body = body.replace("<h1>Shop</h1>", "<h1>Shop: signed in</h1>")
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        if path == "/session":
            self.send_header("Set-Cookie", "sid=1; Max-Age=86400; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        _Shop.posts.append(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                           .decode())
        self.path = "/session"
        self.do_GET()

    def log_message(self, *a):
        pass


def _browser_ready() -> bool:
    from harness.runtime import toolchains

    return _ready() and toolchains.pinned_tool("relay_browser") is not None


# The server, on the pack's own Python, against a real relay browser with a kept profile: it
# opens, reads, finds and clicks; a private address is refused by the relay; browser_handover
# opens the live view (only to this computer's preview: another Host or Origin is refused),
# where the person's own keys sign in, the relay holding that login for their Allow, while the
# agent's other browser tools wait; and the next launch on the same profile is still signed
# in. (The relay reached outside a jail here, through a forwarder of the test's own; its jail
# for the host is the broker's, checked below.)
@pytest.mark.skipif(not _browser_ready(), reason="Scientific Skills, the relay browser or "
                                                 "bubblewrap is missing")
def test_the_person_signs_in_in_the_live_view_and_the_sign_in_is_kept(tmp_path):
    import json
    import shutil
    import socket
    import tempfile
    import threading
    import time
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from websockets.sync.client import connect

    from harness.runtime import browser_relay, toolchains

    _Shop.posts = []
    shop = ThreadingHTTPServer(("127.0.0.1", 0), _Shop)
    threading.Thread(target=shop.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{shop.server_address[1]}"
    profile = tmp_path / "home" / "browser-profiles" / "sign-in"
    short = Path(tempfile.mkdtemp(prefix="hxsb-", dir="/tmp"))
    asked: list = []
    holder: dict = {}

    def on_event(ev):
        if ev.get("event") == "browser_approval":
            asked.append(ev)
            threading.Timer(0.5, lambda: holder["svc"].answer(ev["id"], True)).start()

    def launch():
        holder["svc"] = browser_relay.BrowserService(
            toolchains.pinned_tool("relay_browser"), record=tmp_path / "browser.jsonl",
            downloads=tmp_path / "dl", local=True, parent=short, profile=profile,
            on_event=on_event).start()
        return holder["svc"]

    lst = socket.socket()
    lst.bind(("127.0.0.1", 0))
    lst.listen()

    def pipe(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                with __import__("contextlib").suppress(OSError):
                    s.shutdown(socket.SHUT_RDWR)

    def forward():
        while True:
            try:
                c, _ = lst.accept()
            except OSError:
                return
            u = unix_client.connect(str(holder["svc"].socket))
            for x, y in ((c, u), (u, c)):
                threading.Thread(target=pipe, args=(x, y), daemon=True).start()

    threading.Thread(target=forward, daemon=True).start()
    port = _free_port()
    python = str(install.installed(_entry()) / "venv" / "bin" / "python")
    env = {"PATH": "/usr/bin:/bin", "HASKAP_SIGNIN_PORT": str(port),
           "HASKAP_BROWSER_CDP": f"http://127.0.0.1:{lst.getsockname()[1]}"}

    # The server as its host starts it, and a call of one of its tools (several may be in
    # flight at once, as a host's are: each answer read by its id).
    def server():
        p = subprocess.Popen([python, "-I", str(SHIM)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, env=env, text=True)
        answers: dict = {}
        ready = threading.Condition()
        n = [0]

        def read():
            for line in p.stdout:
                m = json.loads(line)
                with ready:
                    answers[m.get("id")] = m
                    ready.notify_all()

        threading.Thread(target=read, daemon=True).start()

        def ask(method, params):
            with ready:
                n[0] += 1
                mid = n[0]
                p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method,
                                          "params": params}) + "\n")
                p.stdin.flush()
                assert ready.wait_for(lambda: mid in answers, timeout=120), method
                return answers.pop(mid)

        def call(name, **args):
            r = ask("tools/call", {"name": name, "arguments": args})["result"]
            c = r["content"][0]
            return bool(r.get("isError")), c.get("text") or c.get("mimeType")

        got = ask("initialize", {"protocolVersion": "2025-06-18"})
        assert got["result"]["serverInfo"]["name"] == "haskap-browser"
        return p, call

    launch()
    p, call = server()
    try:
        assert call("browser_navigate", url=site + "/") == (False, f"Opened Shop ({site}/)")
        assert "Shop\nSign in" in call("browser_get_page_text")[1]
        err, found = call("browser_find", text="sign in")
        assert not err and found.startswith("[1] a | Sign in"), found
        assert call("browser_click", ref=1)[1].endswith(f"now on {site}/login")
        assert "[2] input password" in call("browser_find")[1]
        assert call("browser_screenshot") == (False, "image/png")
        assert call("browser_javascript", code="await (async () => location.pathname)()") == \
            (False, "/login")
        err, said = call("browser_navigate", url="http://10.1.2.3/")
        assert err and "Haskap refused Page.navigate" in said

        box: dict = {}
        t = threading.Thread(target=lambda: box.update(h=call(
            "browser_handover", reason="Sign in to the shop.", wait_s=45)))
        t.start()
        view = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                page = urllib.request.urlopen(view + "/", timeout=5).read().decode()
                break
            except OSError:
                time.sleep(0.1)
        assert "Sign in to the shop." in page and "Done: hand back to the agent" in page
        # Only this computer's preview of it: another host name or page is refused.
        req = urllib.request.Request(view + "/", headers={"Host": "evil.example"})
        with pytest.raises(urllib.error.HTTPError) as no:
            urllib.request.urlopen(req, timeout=5)
        assert no.value.code == 403
        from websockets.exceptions import InvalidStatus

        with pytest.raises(InvalidStatus):
            connect(f"ws://127.0.0.1:{port}/ws", origin="http://evil.example").close()
        ws = connect(f"ws://127.0.0.1:{port}/ws", origin=view, max_size=None)
        kinds = set()
        while "frame" not in kinds:
            kinds.add(json.loads(ws.recv(timeout=20))["t"])
        # While the person has it, the agent's other browser tools wait (answered at once,
        # unrun).
        assert call("browser_get_page_text") == (False, (
            "The person has the browser in the live view now (browser_handover); call "
            "browser_handover again to wait for them to press Done."))
        for m in ({"t": "mouse", "type": "mousePressed", "x": 5, "y": 5},
                  {"t": "mouse", "type": "mouseReleased", "x": 5, "y": 5},
                  {"t": "key", "key": "Tab"}, {"t": "text", "text": "ada"},
                  {"t": "key", "key": "Tab"}, {"t": "text", "text": "pw-typed-by-person"},
                  {"t": "key", "key": "Enter"}):
            ws.send(json.dumps(m))
        for _ in range(200):
            if _Shop.posts:
                break
            time.sleep(0.1)
        ws.send(json.dumps({"t": "done"}))
        t.join(60)
        ws.close()
        assert box["h"] == (False, (f"The person pressed Done. The browser is yours again, "
                                    f"on {site}/session")), box
        # The login was held for the person's Allow, and only then sent.
        assert [a["action"] for a in asked] == ["login"]
        assert len(_Shop.posts) == 1 and "pw-typed-by-person" in _Shop.posts[0]
    finally:
        p.stdin.close()
        p.wait(10)
        holder["svc"].close()
    # The next launch on the same profile is still signed in.
    launch()
    p, call = server()
    try:
        call("browser_navigate", url=site + "/")
        assert "Shop: signed in" in call("browser_get_page_text")[1]
    finally:
        p.stdin.close()
        p.wait(10)
        holder["svc"].close()
        lst.close()
        shop.shutdown()
        shutil.rmtree(short, ignore_errors=True)
    rows = browser_relay.rows(tmp_path / "browser.jsonl")
    assert [r["status"] for r in rows if r["kind"] == "approval"] == ["asked", "approved"]


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# In its host's real jail (the broker's launch for Claude Code with this pack, the pack's
# browser started for it): the pack's MCP server, started there as its host starts it, reaches
# the relay at HASKAP_BROWSER_CDP and opens and reads a stand-in page, which the relay records.
@pytest.mark.skipif(not _browser_ready(), reason="Scientific Skills, the relay browser or "
                                                 "bubblewrap is missing")
def test_its_browser_server_drives_the_relay_from_its_hosts_jail(tmp_path):
    import json
    import threading
    from http.server import ThreadingHTTPServer

    from harness.runtime import browser_relay

    shop = ThreadingHTTPServer(("127.0.0.1", 0), _Shop)
    threading.Thread(target=shop.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{shop.server_address[1]}/"
    code = f'''
import json, os, subprocess, sys
p = subprocess.Popen([sys.executable, "-I", {str(SHIM)!r}], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, text=True)
said = []
for n, (m, a) in enumerate([("initialize", {{}}),
        ("tools/call", {{"name": "browser_navigate", "arguments": {{"url": {site!r}}}}}),
        ("tools/call", {{"name": "browser_get_page_text", "arguments": {{}}}})]):
    p.stdin.write(json.dumps({{"jsonrpc": "2.0", "id": n, "method": m, "params": a}}) + "\\n")
    p.stdin.flush()
    said.append(json.loads(p.stdout.readline()))
p.stdin.close()
print(json.dumps({{"cdp": os.environ.get("HASKAP_BROWSER_CDP"), "said": said}}))
'''
    try:
        # (Its adapter, where the server is, is bound by the broker for the pack's server.)
        proc = _jailed_python(tmp_path, code, timeout=180)
    finally:
        shop.shutdown()
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["cdp"] == f"http://127.0.0.1:{browser_relay.CDP_PORT}"
    texts = [r["result"]["content"][0]["text"] for r in out["said"][1:]]
    assert texts[0] == f"Opened Shop ({site})" and "Shop\nSign in" in texts[1], texts
    rows = browser_relay.rows(tmp_path / "run" / "browser.jsonl")
    assert [r["url"] for r in rows if r["kind"] == "page" and r["status"] == "opened"] == [site]


# A password or card field's value is never read into what browser_find matches or what the
# page's elements are described as.
def test_the_browser_tools_never_read_a_password_or_card_fields_value(tmp_path):
    import json
    import shutil

    if not shutil.which("node"):
        pytest.skip("no node")
    spec = __import__("importlib.util").util.spec_from_file_location("hbm", SHIM)
    mod = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    script = tmp_path / "t.js"
    script.write_text(f"""
const mk = (type, ac) => ({{tagName: 'INPUT', type, innerText: '', value: 'hunter2',
  disabled: false, placeholder: 'Field', getAttribute: (k) => k === 'autocomplete' ? ac : null,
  getBoundingClientRect: () => ({{width: 5, height: 5}})}});
const els = [mk('password', null), mk('text', 'cc-number'), mk('text', 'name')];
const describe = {mod.DESCRIBE_JS};
const find = {mod.FIND_JS};
global.document = {{querySelectorAll: () => els}};
console.log(JSON.stringify({{described: els.map((e) => describe.call(e)),
  found: find('hunter2').length}}));
""", encoding="utf-8")
    out = json.loads(subprocess.run(["node", str(script)], capture_output=True, text=True,
                                    check=True).stdout)
    assert not any("hunter2" in d for d in out["described"][:2])
    assert "hunter2" in out["described"][2] and out["found"] == 1
