<!-- adapters/deepspot_m_adapter/brief.md
Purpose: What DeepSpot-M's host is told before the task: where its skill is, the Python and the
  histolab environment installed with it (nothing is installed while it runs), how its gated
  weights are reached with the person's Hugging Face token at the pinned revision and kept in
  its model cache between runs (harness.entries.entry_cache), and that it
  asks the person through Haskap's ask_person tool where the skill needs it. {source},
  {install} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How DeepSpot-M runs here

Its skill is in `{source}/skills/deepspot-m/`, read-only; follow it as it is written.

- **Its Python is the `python3` on your PATH**, with deepspotm 1.0.0, PyTorch 2.7.1 on the CPU,
  torchvision, Transformers, PEFT, Lightning, the Hugging Face Hub, AnnData, NumPy, pandas and
  matplotlib already installed. Where the skill says `uv pip install deepspotm==1.0.0`, skip it.
- **Its tiling step's environment is `{install}/envs/histolab/bin/python`** (histolab 0.7.0 with
  OpenSlide, Python 3.10), as the skill's "separate Python 3.10/3.11 environment"; run the tiling
  there and exchange PNG tiles and a coordinate manifest, as `references/whole_slide.md` does.
- Nothing is installed from PyPI while it runs: a package in neither is not available here, so
  say which and carry on without it.
- **Its weights are gated.** The person's Hugging Face token is already in `HF_TOKEN` once they
  connected it in this entry's Setup; never print it or write it to a file, and do not run
  `hf auth login`. Load the model with `revision="48be27af436a50e5c74175680ac2b7b2596a506b"`
  (the skill's pin), always. If the download is refused (401 or 403), the person's access has
  not been approved yet: say so (they ask for it at https://huggingface.co/ratschlab/DeepSpotM)
  and stop that step. The weights are 5.4 GB: Haskap keeps them between runs in this entry's
  model cache, which `HF_HUB_CACHE` points to (checked by Haskap before this run started; on a
  machine, or while another run uses it, it is not set and this run downloads its own copy),
  so `from_pretrained` finds them there once a run has downloaded them. Leave
  `HF_HUB_CACHE` and `HF_HOME` as they are and pass no `cache_dir`; anything other than that
  revision's files is removed from the cache after the run.
- **Ask the person where the skill needs it.** Use the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page
  and waits for the answer, the run held meanwhile. Ask for the slide's resolution, the genes or
  the embedding source when the task does not give them, one question at a time; if no answer
  comes, choose as the skill advises and say what you assumed in your summary.
- **Work in the working copy.** Write the expression tables, AnnData files and maps there, each
  labelled as model predictions, not measured counts. Put files the task wants returned in
  `{outputs}`.

## The task
