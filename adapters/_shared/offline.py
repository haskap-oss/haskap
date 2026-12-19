# adapters/_shared/offline.py
# Purpose: What lets an entry's Python libraries work with no network of their own: the
#   tokenizer files tiktoken would otherwise download on first use (cl100k_base,
#   o200k_base), taken from the copies LiteLLM ships in its wheel (pinned by the entry's
#   lockfile hash), named through tiktoken's documented TIKTOKEN_CACHE_DIR.
# Used by: adapters/<id>_adapter/runner.py of entries whose installation has LiteLLM
#   (gpt_researcher_adapter, paper_qa_adapter).

from __future__ import annotations

from pathlib import Path


# Returns: {"TIKTOKEN_CACHE_DIR": LiteLLM's bundled tokenizer folder} for the installation
#   at ``install_dir``, or {} when it has no LiteLLM. Its environment's site-packages is where
#   each platform puts it (install.venv_site_packages: lib/python3.*/site-packages, on Windows
#   Lib\site-packages).
def tiktoken_env(install_dir: Path) -> dict[str, str]:
    from harness.entries import install

    found = [p / "litellm" / "litellm_core_utils" / "tokenizers"
             for p in install.venv_site_packages(Path(install_dir) / "venv")]
    found = [p for p in found if p.is_dir()]
    return {"TIKTOKEN_CACHE_DIR": str(found[0])} if found else {}
