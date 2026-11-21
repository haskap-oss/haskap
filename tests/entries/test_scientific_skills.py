# tests/entries/test_scientific_skills.py
# Purpose: Checks the Scientific Skills pack (K-Dense's scientific-agent-skills, all 177 kept):
#   138 offered (its OpenRouter, OpenAI and Anthropic calls through the proxy, its services on
#   the person's connected accounts), each left out for its stated reason (a licence that is
#   not open source, a tool outside Python, a package published only as source, a web app or
#   a desktop app), every offered skill's licence open; its scientific Python hash-locked from wheels with PyTorch the CPU-only build and no
#   CUDA; its public databases through the public-web way out; and, where it is installed, the
#   real jail: every module the offered skills' scripts import loads from the pinned
#   environment (but the clients of services that need a key, and one for a model's
#   weights), a few skills' own work runs offline (RDKit, scanpy, Astropy, the exploratory
#   data checker), its public-database client reads a stand-in site through the way out, and a
#   connected account's key and uv reach its jail.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry

# Modules the offered skills' scripts import only for what needs an account, a key or a
# model's weights, which the environment does not install: the Materials Project's client
# (mp_query.py), IBM Quantum's runtime (inspect_runtime.py), Google Scholar's scraper
# (search_google_scholar.py), Selenium (etetoolkit's rendering) and transformers (deepchem's
# transfer learning from a hosted model).
NOT_INSTALLED = {"mp_api", "qiskit_ibm_runtime", "scholarly", "selenium", "transformers",
                 # The service clients its account skills install with uv when they run
                 # (its brief: uv pip install --target), as their own instructions say.
                 "alphagenome", "grpc", "exa_py", "waypoint_bio"}


def _entry() -> registry.Entry:
    e = registry.get("scientific-skills")
    assert e is not None
    return e


def test_every_account_free_skill_is_offered_and_each_left_out_says_why():
    e = _entry()
    m = e.manifest
    assert e.source_refusal() == "" and packs.problems(e) == []
    offered = {s.name for s in m.pack.skills}
    kept = {p.name for p in (e.source_dir / "skills").iterdir() if p.is_dir()}
    # Every skill is kept; those not offered are each named in its manifest with the reason.
    assert len(kept) == 177 and len(offered) == 138 and offered <= kept
    header = (e.adapter_dir / "manifest.yaml").read_text()
    for name in kept - offered:
        assert f"# * {name}:" in header or f" {name}," in header or f", {name}:" in header, name
    # Those that ask OpenRouter themselves go through the proxy on the run's grant.
    assert {"generate-image", "infographics", "research-lookup"} <= offered
    assert m.pack.intercept == ("openrouter.ai", "api.openai.com", "api.anthropic.com")
    assert [r.provider for r in m.pack.tool_routes] == ["openrouter", "openai", "anthropic"]
    # Its services' skills, each on the person's account connected in its Setup; those that
    # spend or order act in the world.
    from harness.entries import accounts

    assert set(m.accounts) <= set(accounts.ACCOUNTS) and len(m.accounts) == 16
    risk = {s.name: s.risk for s in m.pack.skills}
    for name in ("adaptyv", "benchling-integration", "esm", "pyzotero", "alphagenome",
                 "hugging-science", "transformers", "arbor", "hypogenic", "optimize-for-gpu"):
        assert name in offered, name
    assert {n for n, r in risk.items() if r == "R3"} == {"adaptyv", "modal",
                                                       "dnanexus-integration", "tamarind"}
    assert m.pack.tools["uv"] == "uv/uv" and m.compute.gpu == "optional"
    for gone in ("rowan", "matlab", "flowkit",
                 "what-if-oracle", "deepspot-m", "nextflow", "scvi-tools", "pytdc", "vaex",
                 "pyhealth", "13c-metabolic-flux"):
        assert gone not in offered and f" {gone}" in header, gone
    # Every offered skill's own licence (its front matter) is an open one.
    for s in m.pack.skills:
        front = (e.source_dir / s.path / "SKILL.md").read_text()[:3000]
        lic = re.search(r"^license:\s*(.*)$", front, re.MULTILINE)
        assert lic is None or not re.search(r"(?i)noncommercial|NC-SA|proprietary",
                                            lic.group(1)), s.name
    assert m.network.web == "public" and m.network.hosts == ()
    assert m.risk.tier == "R3"


def test_its_environment_is_hash_locked_wheels_with_cpu_torch():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    pins = [ln for ln in lock.splitlines() if ln and not ln[0].isspace() and ln[0] != "#"]
    names = {re.split(r"==| @ ", ln)[0].lower() for ln in pins}
    assert len(names) == len(pins) > 400
    assert all(("==" in ln or " @ https://download-r2.pytorch.org/whl/cpu/" in ln)
               and ln.rstrip().endswith("\\") for ln in pins)
    assert not any(n.startswith(("nvidia-", "triton", "jax-cuda")) for n in names), names
    for need in ("rdkit", "scanpy", "astropy", "biopython", "pymatgen", "qiskit", "pymc",
                 "torch", "torch-geometric", "cantera", "pyopenms", "openmm"):
        assert need in names, need
    assert not names & NOT_INSTALLED


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_entry()) is not None and _bwrap_works()


# Returns: The third-party modules the offered skills' scripts import (not the standard
#   library's, nor a script's own neighbours), with NOT_INSTALLED left out.
def _imports() -> set[str]:
    e = _entry()
    found: set[str] = set()
    for s in e.manifest.pack.skills:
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


# Runs ``code`` with the pack's Python in its host's real jail (offline), in ``ws``.
def _jailed_python(tmp_path: Path, code: str, timeout: int = 900, ro: tuple = ()):
    import socket

    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    ptmp.mkdir()
    (ws / "probe.py").write_text(code)
    relay = socket.socket(socket.AF_UNIX)
    relay.bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "scientific-skills", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", "python3 probe.py"],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [str(p) for p in ro], "rw": [str(ws)]}}
    cmd, env, tok = b.command(req)
    try:
        return subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        relay.close()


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
    assert "/venv/bin/python" in out["python"]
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
        "print(r.json()['ontologyId'])\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir="/tmp"))
    gate = way_out.HostsGate((), parent=ptmp, record=run / way_out.RECORD,
                             entry_id="claude-code", web=True, web_limit=10, local=False)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "scientific-skills",
           "proxy_socket": "/tmp/" + gate.path.relative_to(ptmp).as_posix(),
           "plan": {"argv": ["/bin/sh", "-c", "python3 probe.py"],
                    "env": {"HOME": str(ws), "REQUESTS_CA_BUNDLE": str(ws / "ca.pem")},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    try:
        cmd, env, tok = b.command(req)
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=180, check=False)
    finally:
        gate.close()
        site.close()
        import shutil

        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0 and proc.stdout.strip() == "go", (proc.stdout, proc.stderr)
    rows = way_out.rows(run)
    assert [r["target"] for r in rows if r["allowed"]] == [f"{name} ({addr}):443"], rows


# The real jail, offline: a connected account's key reaches the host's jail under the variable
# its skill reads (beside the environment, as a grant token does), and uv, which its account
# skills add their service's client with, runs from PATH.
@pytest.mark.skipif(not _ready(), reason="Scientific Skills is not installed, or no sandbox")
def test_a_connected_account_and_uv_reach_its_jail(tmp_path, monkeypatch):
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda m: {"BENCHLING_API_KEY": "bk-test-key"})
    code = ("import os, subprocess\n"
            "print('key=' + os.environ.get('BENCHLING_API_KEY', ''))\n"
            "print(subprocess.run(['uv', '--version'], capture_output=True, text=True)"
            ".stdout.strip())\n")
    proc = _jailed_python(tmp_path, code)
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert "key=bk-test-key" in proc.stdout and "uv 0.12.23" in proc.stdout
