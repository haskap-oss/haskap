# tests/local_llm/test_local_llm_pins.py
# Purpose: The real pins of local models in config/toolchains.yaml (section local_models) are whole and sound: three runtimes (llama.cpp, Ollama, vLLM) each pinned by version, licence, and download size and sha256 (vLLM by its hash-locked requirements file, which locks the pinned wheel); every model with a licence the licence policy allows freely, a family Haskap knows, its memory and context, and files (or an Ollama manifest kept in the checkout whose sha256, size and layers match the pin); a changed pin is a new folder; macOS is refused with a reason; and whether each runtime suits and each model fits a computer, in words.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace

import pytest

from harness.local_llm import catalogue, hardware
from harness.paths import harness_root
from harness.runtime import licences, toolchains

RUNTIMES = catalogue.runtimes()
MODELS = [m for r in RUNTIMES for m in r.models]


# The pins are read as on x64 Linux, the platform they are for, unless a test names another
# (config/toolchains.yaml pins no local model runtime for Windows, where each says so).
@pytest.fixture(autouse=True)
def _on_linux(monkeypatch):
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "linux-x64")


def test_three_runtimes_are_pinned_whole():
    runtimes = catalogue.runtimes()               # (read here, as on Linux: _on_linux)
    assert [r.id for r in runtimes] == ["llama_cpp", "ollama", "vllm"]
    for r in runtimes:
        assert r.version and r.licence in ("MIT", "Apache-2.0") and r.source.startswith("https://")
        assert not catalogue.licence_problem(r.licence)
        if r.id == "vllm":
            text = (harness_root() / r.requirements).read_text(encoding="utf-8")
            assert f"vllm=={r.version}" in text and f"sha256:{r.wheel['sha256']}" in text
            assert r.needs == "nvidia" and r.area == "contrib" and r.nonfree
        else:
            assert r.url.startswith("https://github.com/") and len(r.sha256) == 64 and r.size > 0
            assert r.binary and len(r.binary_sha256) == 64


@pytest.mark.parametrize("m", MODELS, ids=[f"{m.runtime}-{m.id}" for m in MODELS])
def test_each_model_is_licence_clean_and_complete(m):
    allowed = set(licences.policy()["permissive"])
    assert m.licence in allowed
    assert m.family in ("alibaba", "ibm", "openai") and m.memory_mb > 0 and m.context > 0
    assert m.native_context >= m.context and m.size > 0 and m.summary and m.good_at
    if m.runtime == "ollama":
        body = (harness_root() / m.manifest["path"]).read_bytes()
        assert len(body) == m.manifest["size"]
        assert hashlib.sha256(body).hexdigest() == m.manifest["sha256"]
        doc = json.loads(body)
        assert m.size == doc["config"]["size"] + sum(x["size"] for x in doc["layers"])
        assert ":" in m.served
    else:
        assert m.source.startswith("https://huggingface.co/") and len(m.revision) == 40
        assert all(len(f["sha256"]) == 64 and f["size"] > 0 for f in m.files)
    if m.runtime == "vllm":
        assert m.gpu_mb > 0


def test_the_smallest_model_of_each_runtime_runs_on_any_laptop():
    for r in RUNTIMES:
        small = min(r.models, key=lambda m: m.size)
        assert small.size <= 2 * 1024 ** 3, (r.id, small.id)
    for r in ("llama_cpp", "ollama"):
        big = max(catalogue.runtime(r).models, key=lambda m: m.memory_mb)
        assert 16 * 1024 <= big.memory_mb <= 32 * 1024, big.id


def test_a_changed_pin_is_a_new_folder():
    r = catalogue.runtime("llama_cpp")
    m = r.models[0]
    assert catalogue.model_home(m) != catalogue.model_home(replace(m, revision="0" * 40))
    changed = replace(r, decl={**r.decl, "sha256": "0" * 64})
    assert catalogue.runtime_home(r) != catalogue.runtime_home(changed)
    # The words the person reads are not pins.
    assert catalogue.runtime_home(r) == catalogue.runtime_home(
        replace(r, decl={**r.decl, "summary": "other words"}))


def test_macos_is_refused_with_a_reason(monkeypatch):
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "darwin-arm64")
    for r in catalogue.runtimes():
        assert r.unavailable, r.id
        assert not hardware.suits(r, hardware.Machine(memory_mb=65536))[0]


def test_arm64_linux_takes_its_own_downloads(monkeypatch):
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "linux-arm64")
    llama = catalogue.runtime("llama_cpp")
    assert "ubuntu-arm64" in llama.url and llama.sha256 == \
        "dc7aa17a67884619b7223870aca9fd6addbc01717713b04a714add1c31137359"
    assert "arm64" in catalogue.runtime("ollama").url
    assert catalogue.runtime("vllm").requirements.endswith("aarch64.txt")


def test_suits_and_fits_say_so_in_words():
    laptop = hardware.Machine(memory_mb=8192)
    big = hardware.Machine(memory_mb=65536, nvidia=True, gpu_name="an RTX 4090", gpu_mb=24576)
    vllm = catalogue.runtime("vllm")
    assert hardware.suits(vllm, laptop) == (False, "Not suitable here: this computer has no NVIDIA graphics card.")
    assert hardware.suits(vllm, big) == (True, "Suits this computer: it has an RTX 4090.")
    assert hardware.suits(catalogue.runtime("llama_cpp"), laptop)[0]
    small = catalogue.model("llama_cpp", "qwen3.5-0.8b")
    huge = catalogue.model("llama_cpp", "qwen3.6-35b-a3b")
    assert hardware.fits(small, laptop) == (True, "Fits this computer: it needs about 2 GB of its 8 GB memory.")
    ok, words = hardware.fits(huge, laptop)
    assert not ok and words.startswith("Too big for this computer: it needs about 23 GB")
    assert hardware.fits(catalogue.model("vllm", "qwen3.5-9b"), big)[0]
    assert not hardware.fits(catalogue.model("vllm", "qwen3.5-9b"), laptop)[0]


@pytest.mark.skipif(sys.platform == "win32", reason="a PCI device's folder is named "
                    "like 0000:01:00.0, a name Windows does not allow")
def test_an_nvidia_card_is_seen_from_the_pci_devices(tmp_path):
    dev = tmp_path / "0000:01:00.0"
    dev.mkdir()
    (dev / "vendor").write_text("0x10de\n", encoding="utf-8")
    (dev / "class").write_text("0x030000\n", encoding="utf-8")
    assert hardware._nvidia_listed(tmp_path)
    (dev / "vendor").write_text("0x1002\n", encoding="utf-8")
    assert not hardware._nvidia_listed(tmp_path)


# The parsers of the pinned vLLM 0.33.0 (vllm/tool_parsers/__init__.py and vllm/reasoning/
# __init__.py of its wheel) a pinned model may name: without a tool parser, vLLM gives a model's
# tool call back as text and an agent never runs it.
VLLM_TOOL_PARSERS = {"qwen3_coder", "qwen3_xml", "qwen3_json", "hermes", "openai", "granite4"}
VLLM_REASONING_PARSERS = {"qwen3", "openai_gptoss"}


@pytest.mark.parametrize("m", [m for m in MODELS if m.runtime == "vllm"],
                         ids=[m.id for m in MODELS if m.runtime == "vllm"])
def test_each_vllm_model_names_the_parsers_of_its_tool_calls_and_reasoning(m):
    assert m.tool_parser in VLLM_TOOL_PARSERS, m.id
    assert m.reasoning_parser in VLLM_REASONING_PARSERS, m.id
    want = ("openai", "openai_gptoss") if m.id.startswith("gpt-oss") else ("qwen3_coder", "qwen3")
    assert (m.tool_parser, m.reasoning_parser) == want, m.id
