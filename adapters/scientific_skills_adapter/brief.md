<!-- adapters/scientific_skills_adapter/brief.md
Purpose: What the Scientific Skills pack's host is told before the task: its pinned Python, the
  environments its service skills' packages are already installed in (nothing is installed
  while it runs), and how the person's connected accounts reach it. {install} and {outputs}
  are filled in per run; this comment is left out.
  {bin} and {exe} are where an environment keeps its programs and what their names end with
  (Scripts and .exe on Windows); its Windows-only lines are between windows markers, and the
  lines of the skills not offered on Windows between not-windows ones.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Scientific Skills here

The Scientific Skills pack's skills are offered to you; pick the ones that fit the task by
their descriptions. On Linux arm64 the few that need what is published for Linux x86-64 alone
are not offered, and the rows below for them do not apply; nor on Windows those that need what
has no Windows build (pysam, cellxgene-census, geniml, deeptools, pytdc, mageck, pathml,
pufferlib, relion, diffdock, omero-integration, nextflow and the container skills below).
<!-- windows -->
Folders are written with `/`, which PowerShell, Python and every program here read.
<!-- /windows -->

- **Its scientific Python is the `python3` on your PATH** (NumPy, pandas, SciPy, RDKit, scanpy,
  Biopython, PyTorch on the CPU and some 450 more), read-only. Its TeX (`pdflatex`,
  `xelatex`, `latexmk`) and `pdftoppm` are on your PATH too.
- **A skill that installs its own packages has them already**, at the versions its SKILL.md
  pins, each in an environment of its own under `{install}/envs/` (read-only). Where the skill
  says to make a virtual environment and `uv pip install` or `pip install` into it, skip both
  and use that environment's programs instead:

  | Skill | Use |
  | --- | --- |
  | adaptyv | `{install}/envs/adaptyv/{bin}/python{exe}` (adaptyv-sdk at its commit) |
  | alphagenome | `{install}/envs/alphagenome/{bin}/python{exe}` |
  | benchling-integration | `{install}/envs/benchling/{bin}/python{exe}` (benchling-sdk 1.25.0, Biopython) |
  | dnanexus-integration | `{install}/envs/dnanexus/{bin}/dx{exe}` and `.../{bin}/python{exe}` (dxpy 0.415.0) |
  | esm | `{install}/envs/esm/{bin}/python{exe}` (esm 3.4.1.post1) |
  | exa-search | `{install}/envs/exa/{bin}/python{exe}` and `.../{bin}/dotenv{exe}` |
  | hypogenic | `{install}/envs/hypogenic/{bin}/python{exe}`, its commands in the same folder |
  | lamindb | `{install}/envs/lamindb/{bin}/python{exe}` and `.../{bin}/lamin{exe}` |
  | modal | `{install}/envs/modal/{bin}/python{exe}` and `.../{bin}/modal{exe}` |
  | paperclip | `{install}/envs/paperclip/{bin}/paperclip{exe}` |
  | pyzotero | `{install}/envs/pyzotero/{bin}/python{exe}` |
  | tamarind | `{install}/envs/tamarind/{bin}/python{exe}`, its CLI in the same folder |
  | transformers | `{install}/envs/transformers/{bin}/python{exe}` (Transformers 5.18, PyTorch on the CPU) |
  | waypoint-bio | `{install}/envs/waypoint/{bin}/python{exe}` |
  | hugging-science | `{install}/envs/transformers/{bin}/python{exe}` (its pins, with gradio-client) |
  | cirq | `{install}/envs/cirq-google/{bin}/python{exe}` for cirq-google (Google's devices) |
  | pennylane | `{install}/envs/pennylane/{bin}/python{exe}` for its device plugins (Qiskit, Cirq, IonQ, Braket) |
  | citation-management | `{install}/envs/scholarly/{bin}/python{exe}` for its Google Scholar search |
  | 13c-metabolic-flux | `{install}/envs/mfa/{bin}/python{exe}` (mfapy at its commit, NLopt) |
  | etetoolkit | `{install}/envs/ete/{bin}/python{exe}` (ete4 4.4.0 with its rendering) |
  | flowkit | `{install}/envs/flowkit/{bin}/python{exe}` (FlowKit 1.3.2) |
  | histolab | `{install}/envs/histolab/{bin}/python{exe}` (histolab 0.7.0, OpenSlide; Python 3.10) |
  | rowan | `{install}/envs/rowan/{bin}/python{exe}` (rowan-python 3.2.0, stjames 0.0.279, RDKit, pandas, FastAPI) |
  | deepspot-m | `{install}/envs/deepspot/{bin}/python{exe}` (deepspotm 1.0.0, PyTorch 2.7.1 on the CPU, torchvision, Transformers, PEFT, Lightning, the Hugging Face Hub, AnnData); its tiling on histolab's |
  | opentrons-integration | `{install}/envs/opentrons/{bin}/python{exe}` and `.../{bin}/opentrons_simulate{exe}` |
  | phylogenetics | `{install}/envs/phylo/{bin}/python{exe}` (ete3 3.1.3, PyQt5) |
  | pyhealth | `{install}/envs/pyhealth/{bin}/python{exe}` (PyHealth 2.1.0) |
  | scvelo | `{install}/envs/velocity/{bin}/python{exe}` (scVelo 0.3.4 with its pins) |
  | scvi-tools | `{install}/envs/scvi/{bin}/python{exe}` (scvi-tools 1.5.1, scanpy 1.12.4) |
  | tellurium | `{install}/envs/tellurium/{bin}/python{exe}` (Tellurium 2.2.13.1 and its libraries) |
  | torchdrug | `{install}/envs/torchdrug/{bin}/python{exe}` (TorchDrug 0.2.1, PyTorch 2.0; Python 3.10) |
  | datalad | `{install}/envs/datalad/{bin}/datalad{exe}` (DataLad 1.6.5, with git-annex in the same folder) |
  | timesfm-forecasting | `{install}/envs/timesfm/{bin}/python{exe}` (TimesFM 3.0.2 with PyTorch); load its checkpoints from `{install}/models/timesfm-2.5-200m-pytorch` (or `.../timesfm-3.0-pytorch`) in place of the Hugging Face name: they are pinned and installed, nothing is downloaded |
  | vaex | `{install}/envs/vaex/{bin}/python{exe}` (vaex-core 4.19.0, vaex-hdf5, vaex-viz, vaex-ml) |
  | transformers' ONNX export | `{install}/envs/waypoint/{bin}/python{exe}` (optimum-onnx needs Transformers 4.57) |
<!-- not windows -->
  | deeptools | `{install}/envs/deeptools/{bin}/` (deepTools 4.0.0 and its commands) |
  | pytdc | `{install}/envs/pytdc/{bin}/python{exe}` (PyTDC 1.1.15; Python 3.11) |
  | mageck | `{install}/envs/mageck/{bin}/mageck{exe}` (MAGeCK 0.5.9.5 with RRA and mageckGSEA; Python 3.11); its `--pdf-report` runs on the R below (on Linux arm64 there is none) |
  | pathml | `{install}/envs/pathml/{bin}/python{exe}` (PathML 3.0.8, OpenSlide and Bio-Formats on the pinned JDK, `JAVA_HOME` set; Python 3.11); call `javabridge.kill_vm()` when done with Bio-Formats, or Python waits for the JVM at exit |
  | pufferlib | `{install}/envs/pufferlib/{bin}/python{exe}` and `.../{bin}/puffer{exe}` (PufferLib 3.0.0 with its Ocean environments and PuffeRL trainer, Gymnasium 0.29.1, PettingZoo 1.24.1, PyTorch on the CPU; Python 3.11); train with `--train.device cpu`, and leave `--train.compile` unset (its parser reads "False" as true); run it from a folder of the working copy (it links its `resources` folder into the current one) |
  | relion | `{install}/relion/bin/` (RELION 5.0.1's CPU programs, `relion_refine_mpi`, `relion_postprocess`, `relion_image_handler` and the rest, on your PATH) with MPICH's `mpirun`: run its helper as SKILL.md says (`mpirun -np 3 relion_refine_mpi`, ranks on this computer only); its Python tools (Blush, ModelAngelo, DynaMight, class ranker, Topaz, the `relion_python_*` commands) and GPU builds are not installed |
  | omero-integration | `{install}/envs/omero/{bin}/python{exe}` (omero-py 5.22.1 with ZeroC IcePy 3.6.5) and `.../{bin}/omero{exe}` for its CLI; `omero import` needs `--clientdir {install}/omero-java/libs` |
  | tiledbvcf | `{install}/envs/tiledb/{bin}/python{exe}` for TileDB Cloud (tiledb-cloud 0.14.4, TileDB-Py); `bcftools`, `bgzip` and `tabix` are on your PATH; local TileDB-VCF work runs in its own image through `docker` (`docker.io/tiledb/tiledbvcf-py:0.40.3@sha256:0162c99df3b0fa518ad55bf8b1a4c5c7be0356578a5b7de403103241052607d2`, or `docker.io/tiledb/tiledbvcf-cli:0.40.3@sha256:a474a1d3e58a3df565a9d0abcf4dd47b37d1e64ccc8eaefe74c97856498d5ac5` for its CLI) |
  | diffdock | `{install}/envs/diffdock/{bin}/python{exe} -m inference` with `PYTHONPATH={install}/diffdock` (DiffDock v1.1.3, PyTorch 1.13.1 on the CPU; Python 3.10), run from a folder of the working copy (it writes its SO(3) tables into the current folder), with `TORCH_HOME={install}/models/torch` and `--model_dir {install}/models/diffdock/v1.1/score_model --confidence_model_dir {install}/models/diffdock/v1.1/confidence_model`: nothing is downloaded. `--protein_sequence` (ESMFold, which upstream runs on CUDA only): on this computer's NVIDIA GPU, when `{install}/envs/diffdock-cuda` and `$DIFFDOCK_ESMFOLD_TORCH_HOME` are both there, `{install}/envs/diffdock-cuda/{bin}/python{exe} -m inference` instead (its environment.yml's CUDA 11.7 stack with OpenFold) with `TORCH_HOME=$DIFFDOCK_ESMFOLD_TORCH_HOME` (the ESMFold, ESM-2 3B and 650M weights); without them, use `--protein_path` |
  | nextflow | `{install}/envs/nfcore/{bin}/nf-core{exe}` for nf-core tools (4.1.0); `nextflow` (26.04.6 on the pinned JDK 17) and `nf-test` (0.9.5) are on your PATH; `-profile docker` runs on the container daemon below |
  | pacsomatic | its helper with `--profile docker` and `--executor local` (no cluster scheduler is on this computer), on the same Nextflow; a real tumour and normal pair needs far more memory than this run has |
  | latchbio-integration | `{install}/envs/latch/{bin}/latch{exe}` and `.../{bin}/python{exe}` (latch 2.77.1); first `mkdir -p ~/.latch && ln -sf "$LATCH_TOKEN_FILE" ~/.latch/token` (never print it); register with `latch register --no-remote` (its remote registration needs SSH, which no run has) |
<!-- /not windows -->
<!-- windows -->
  | latchbio-integration | `{install}/envs/latch/{bin}/latch{exe}` and `.../{bin}/python{exe}` (latch 2.77.1); first copy `$env:LATCH_TOKEN_FILE` to `~/.latch/token` (`New-Item -ItemType Directory -Force ~/.latch; Copy-Item $env:LATCH_TOKEN_FILE ~/.latch/token`; never print it); `latch register` is not available here (its local build needs a container daemon, its remote one SSH) |
<!-- /windows -->
  | parallel-web, research-lookup and the other skills that name it | `parallel-cli` on your PATH (parallel-web-tools), with the person's Parallel account from this entry's Setup (never run `parallel-cli login`) |
  | arbor | `arbor` on your PATH (the Arbor project's own command line), beside the skill's own way of running its loop |
  | bulk-rnaseq | `multiqc` on your PATH; its other programs are below |
  | paperzilla | `pz` (0.7.1) on your PATH, signed in from this entry's Setup (never run `pz login` yourself; if it says you are not signed in, say so and stop) |
  | pi-agent | `pi` (0.99.2), `node` and `npm` on your PATH; its packages (pi-subagents, pi-mcp-adapter, pi-interview, pi-web-access) at `{install}/node-packages/node_modules/<name>`: `pi install <that folder> -l` in place of `npm:<name>` |
  | autoskill | `{install}/envs/autoskill/{bin}/python{exe}` (httpx, PyYAML, sentence-transformers 6.1.0, PyTorch on the CPU): copy its `config.yaml` into the working copy, set `embeddings.model` to `{install}/models/all-MiniLM-L6-v2` with `local_files_only: true` (pinned and installed: nothing is downloaded), and pass `--config <that copy>` and `--out` a folder of `{outputs}`. Screenpipe (`http://localhost:3030`, `SCREENPIPE_TOKEN`) and LM Studio (`http://localhost:1234/v1`, `LM_API_TOKEN` when set) are the person's own servers on this computer, reached as at home; `backend: claude` drafts on the run's model instead (through Haskap's proxy). Run it only when the task asks to analyse the person's own recent work |

  The optional plugins and companions other skills add (Qiskit's add-ons and IBM Runtime,
  Cirq's IonQ, AQT and Pasqal plugins, bbknn, pingouin, lifelines, the spike sorters, the BIDS
  converters, pydicom's decoders, mlflow, captum, sb3-contrib, mp-api and more) are already
  importable from `python3` itself.

  Nothing is installed from PyPI while it runs: a package that is in none of these is not
  available here, so say which and carry on without it.
<!-- not windows -->
- **Programs beside Python, on Linux x86-64** (not on Linux arm64, where they are not installed),
  all on your PATH; where a skill says to install one with `apt`, `brew` or `conda`, skip that:
  - alignments and trees: `mafft`, `iqtree3`, `FastTree`, `trimal`; `blastn`, `blastp`, `blastx`,
    `tblastn`, `tblastx`, `makeblastdb`, `blastdbcmd` (no database is installed: make one from
    your sequences, or search NCBI's as the skill says);
  - sequencing: `fastqc`, `fastp`, `trim_galore`, `salmon`, `STAR`, `featureCounts` (and Subread's
    `subread-align`, `subread-buildindex`, `subjunc`), `samtools`, `bedtools`; a whole human
    genome's STAR index needs more memory than this run has: use `salmon` there;
  - images and brains: `dcm2niix`, `magick`, `ffmpeg`, `ffprobe`, `exiftool`;
  - documents: `soffice` (LibreOffice: `soffice --headless --convert-to pdf`), `pandoc`, `pdfinfo`,
    `pdftotext`, `pdffonts`, `pdfimages`; Plotly's `fig.write_image` works as it is (Kaleido, on a
    pinned browser);
  - `octave` (GNU Octave 11.3.0, its figures by gnuplot) for matlab's code; MATLAB itself is not
    here: say so when the code needs a toolbox Octave has not;
  - `R` and `Rscript` (R 4.5.3 with Bioconductor 3.22): Seurat, SeuratObject, SingleCellExperiment,
    SummarizedExperiment, zellkonverter, HDF5Array, fgsea, ggplot2, pheatmap, gplots, xtable, knitr,
    rmarkdown, BiocManager and remotes. An R package that is not there can be installed into a
    folder of the working copy (`.libPaths()`) only when it has nothing to compile;
  - `rg` (ripgrep).
- **Containers**: `docker` on your PATH talks to a real container daemon (rootless Podman) for
  the skills that run their project's image: Nextflow's and pacsomatic's `-profile docker`,
  qiime2-amplicon (`quay.io/qiime2/qiime2:2026.7@sha256:de709e34b67aac3da63b253365eb6c08b5c0228c62fcdf51718d171ef938ea67`),
  cellprofiler (`cellprofiler/cellprofiler:4.2.8`), tiledbvcf's local work and
  `latch register --no-remote`. Images are pulled through the run's way out. A container sees
  only the run's writable folders (the working copy and `{outputs}`): copy a skill's own files
  and any input from elsewhere into the working copy first, and mount them from there.
<!-- /not windows -->
<!-- windows -->
- **No containers here**: this Windows computer has no container daemon, so the skills that
  run a project's image (nextflow, pacsomatic, qiime2-amplicon, cellprofiler, tiledbvcf) are
  not offered, and `docker` is not on your PATH.
<!-- /windows -->
- **This computer's own servers**: only those this pack names: Screenpipe on port 3030 and LM
  Studio on 1234 (autoskill), and an Open Notebook whose connected address is on `localhost`.
- **The browser** (fictiv, ginkgo-cloud-lab): the person's browser for these skills is
  Haskap's, through the `browser` MCP tools (`browser_navigate`, `browser_get_page_text`,
  `browser_find` with refs for `browser_click`, `browser_type`, `browser_select` and
  `browser_upload`, `browser_javascript` for the skills' own scripts: paste a script's text as
  its `code`, `browser_screenshot`, `browser_tabs`, `browser_wait`, `browser_dialog`). It keeps
  the person's sign-ins from earlier runs. On a sign-in page, or where a card must be typed,
  call `browser_handover` with the reason: the person opens its live view from the run's page,
  signs in or types the card themselves and presses Done; call it again until it says they
  did. Never ask for, or type, a password or a card number. Every sign-in, payment and order
  also waits for the person's Allow on the run's page; a step you are refused, or that they
  decline, is not done: say so. Upload files from the working copy (`browser_upload` with
  their absolute paths). A file the browser downloads is handed on with the run's outputs
  when it ends, not readable while it runs: fetch a template from its link with `curl` or
  Python instead.
- **Accounts**: a service skill works with the person's account once they connect it in this
  entry's Setup; its key is then already in the variable the skill names (for example
  `BENCHLING_API_KEY`, `HF_TOKEN`). Never print a key or write it to a file. If it is not set,
  say which account to connect and stop that step.
  An OMERO server is reached at the connected `OMERO_HOST` on its Ice port (`OMERO_PORT`, 4064
  by default), or by its WebSocket address (`OMERO_HOST=wss://<server>/omero-ws`, on port
  443) with `BlitzGateway` as its SKILL.md shows. Open Notebook is the person's own instance
  at `OPEN_NOTEBOOK_URL`.
- **Model calls** a skill makes itself (OpenRouter, OpenAI, Anthropic clients) go through
  Haskap's proxy on the run's connection; their keys are already set.
- **Spending**: Adaptyv Bio, Fictiv and Ginkgo Cloud Lab orders, Modal, DNAnexus, Tamarind Bio, Latch and TileDB Cloud jobs cost the person
  money. Do them only when the task asks for exactly that, and say what you ordered or ran.
- Put files the task wants returned in `{outputs}`.

- **rowan, what-if-oracle and deepspot-m are under licences that are not free** (Rowan's terms;
  CC BY-NC-SA 4.0; PolyForm Noncommercial), each kept apart from the rest; use them as the
  others, within what the person said their work is.
- **rowan.** The person's Rowan API key is already in `ROWAN_API_KEY` once they connected it in
  this entry's Setup; rowan-python reads it from there. Never print it, write it to a file or set
  `rowan.api_key` in code. If it is not set, say that the Rowan account needs connecting in this
  entry's Setup and stop that step. Where the skill says `uv pip install "rowan-python==3.2.0"`,
  skip it. Every workflow spends the person's Rowan credits, billed to their account: check
  `rowan.whoami()` first (credits and enabled workflows), submit only the workflows the task
  asks for, set `max_credits` where the skill advises, and for a campaign of more than a few
  workflows run a small pilot first and ask the person before the rest; say in your summary what
  you submitted and the credits it spent. Rowan's webhooks need a public address, which this run
  does not have: wait for results with `result()` or `stream_result()` instead.
- **deepspot-m.** Where the skill says `uv pip install deepspotm==1.0.0`, skip it. Its tiling
  step runs on the histolab environment, as the skill's "separate Python 3.10/3.11 environment";
  exchange PNG tiles and a coordinate manifest, as `references/whole_slide.md` does. Its weights
  are gated: the person's Hugging Face token is already in `HF_TOKEN` once they connected it in
  this entry's Setup; never print it or write it to a file, and do not run `hf auth login`. Load
  the model with `revision="48be27af436a50e5c74175680ac2b7b2596a506b"` (the skill's pin), always.
  If the download is refused (401 or 403), the person's access has not been approved yet: say so
  (they ask for it at https://huggingface.co/ratschlab/DeepSpotM) and stop that step. The weights
  are 5.4 GB: Haskap keeps them between runs in this entry's model cache, which `HF_HUB_CACHE`
  points to (on a machine, or while another run uses it, it is not set and this run downloads its
  own copy); leave `HF_HUB_CACHE` and `HF_HOME` as they are and pass no `cache_dir`. Label its
  expression tables, AnnData files and maps as model predictions, not measured counts.
- **Ask the person where these three skills need it.** Use the `ask_person` tool (the
  `haskap-ask` server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on
  the run page and waits for the answer, the run held meanwhile. Ask for rowan's molecules, the
  protonation or pocket, or a go-ahead before spending many credits; deepspot-m's slide
  resolution, genes or embedding source; what-if-oracle's decision, its horizon or the facts the
  task does not give; one question at a time. If no answer comes, do only what the task plainly
  asks, choose as the skill advises, and say what you assumed in your summary.

## The task
