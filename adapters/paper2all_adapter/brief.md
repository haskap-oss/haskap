<!-- adapters/paper2all_adapter/brief.md
Purpose: What Paper2All's host is told before the task: that Paper2All is installed (no clone,
  no pip install, no .env), where its writable copy is and how its programs are run, which
  models and keys it reaches through Haskap, and where its outputs go. {install} and {outputs}
  are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Paper2All here

The `paper-2-web` skill is offered to you. **Paper2All is already installed** at the pinned
commit with its whole Python 3.11 environment, its models and its browser: do not `git clone`
it, `pip install` anything or write a `.env` file. Skip the skill's installation steps.

- **Its tree** is a writable copy that `paper2all --where` makes (once) and prints:
  `~/Paper2All`. Run its programs from there, with the `python` on your PATH (its own
  environment's): `pipeline_all.py` at its root, `PWAgent/pipeline_v3.py` under `Paper2Web/`,
  `PWAgent/web_link_v3.py --v0_dir <website>/v0 --max_try <rounds>` (its refiner, which
  `pipeline_v3.py` itself never runs a round of), `python -m PosterAgent.new_pipeline` under
  `paper2all/Paper2Poster/`, and `pragent/run.py` under `AutoPR/`.
- **Paper2Video**: `paper2video <options>` runs its `pipeline_light.py` (`--model_name_t`,
  `--model_name_v`, `--result_dir`, `--paper_latex_root`, `--ref_img`, `--ref_audio`) in that
  copy on its own environment, with Tectonic and FFmpeg on your PATH and its speech models.
  It runs only on a computer with an NVIDIA GPU (its cursor step uses CUDA): elsewhere
  `paper2video` says so; then say so too, and make what else the task asks for. Its narration
  uses the person's ElevenLabs account (`ELEVENLABS_API_KEY`, set when they connected it in
  this entry's Setup); its talking head (`pipeline.py` with Hallo2) is not installed.
- **`paper2all <options>`** runs `pipeline_all.py` in that copy: `--input-dir <folder with the
  paper's PDF, or the PDF>`, `--output_dir <folder>` (with an underscore: the README's
  `--output-dir` is not its option), `--model-choice 1 2 3` (1 Paper2Web, 2 Paper2Poster, 3
  AutoPR; all three by default), `--pdf-path`, `--poster-width-inches`,
  `--poster-height-inches`. `paper2all --help` lists them.
- **Models**: OpenRouter and OpenAI are reached through Haskap's proxy on the person's
  OpenRouter or OpenAI connection. `OPENROUTER_API_KEY` and `OPENAI_API_KEY` are already set to
  a grant of this run (never a real key): leave them as they are and never print them. Model
  names are the programs' own (`openrouter_qwen3_30b_a3b`, `4o`, `gpt-4.1` and the rest).
- **Posters**: `pipeline_all.py`'s poster module (`--model-choice 2`) asks Paper2Poster for a
  model named `openrouter_4o`, which Paper2Poster does not know, so it fails as published. Make
  a poster with Paper2Poster's own pipeline instead, as its README says: under
  `paper2all/Paper2Poster/`, `python -m PosterAgent.new_pipeline --poster_path <paper.pdf>
  --model_name_t <model> --model_name_v <model> --poster_width_inches 48
  --poster_height_inches 36`, with a model it names (`4o`, `gpt-4.1`, `openrouter_qwen_vl_72b`,
  `openrouter_qwen_vl_7b`...); its poster is in `<model_t_model_v>_generated_posters/`.
- **Take your time**: a website or a poster takes 10 to 30 minutes on the CPU (docling reads
  every page with its layout, table and OCR models first). Run each program in the
  foreground with a long timeout, and read its log when it stops.
- Put what it makes (the website's folder, the poster's `.pptx` and `.png`, the posts) in the
  working copy or in `{outputs}`, and say which program made each.

## The task
