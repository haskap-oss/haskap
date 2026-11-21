<!-- adapters/scientific_skills_adapter/brief.md
Purpose: What the Scientific Skills pack's host is told before the task: its pinned Python and
  how to add a package a skill names, and how the person's connected accounts reach it.
  {install} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Scientific Skills here

The Scientific Skills pack's skills are offered to you; pick the ones that fit the task by
their descriptions.

- **Its scientific Python is the `python3` on your PATH** (NumPy, pandas, SciPy, RDKit, scanpy,
  Biopython, PyTorch on the CPU and some 450 more), read-only. Its TeX (`pdflatex`,
  `xelatex`, `latexmk`) and `pdftoppm` are on your PATH too.
- **A package a skill tells you to install** (a service's SDK such as `alphagenome`,
  `pyzotero`, `lamindb`, `exa-py`, `transformers`): install it beside the pinned environment
  with `uv pip install --python python3 --target .pydeps <package>`, then run your script with
  `PYTHONPATH=.pydeps python3 ...`. Packages come from PyPI through Haskap's one way out, each
  connection recorded, and every command is checked first.
- **Accounts**: a service skill works with the person's account once they connect it in this
  entry's Setup; its key is then already in the variable the skill names (for example
  `BENCHLING_API_KEY`, `HF_TOKEN`). Never print a key or write it to a file. If it is not set,
  say which account to connect and stop that step.
- **Model calls** a skill makes itself (OpenRouter, OpenAI, Anthropic clients) go through
  Haskap's proxy on the run's connection; their keys are already set.
- **Spending**: Adaptyv Bio orders, Modal, DNAnexus and Tamarind Bio jobs cost the person
  money. Do them only when the task asks for exactly that, and say what you ordered or ran.
- Put files the task wants returned in `{outputs}`.

## The task
