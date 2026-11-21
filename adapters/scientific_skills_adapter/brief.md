<!-- adapters/scientific_skills_adapter/brief.md
Purpose: What the Scientific Skills pack's host is told before the task: its pinned Python, the
  environments its service skills' packages are already installed in (nothing is installed
  while it runs), and how the person's connected accounts reach it. {install} and {outputs}
  are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Scientific Skills here

The Scientific Skills pack's skills are offered to you; pick the ones that fit the task by
their descriptions.

- **Its scientific Python is the `python3` on your PATH** (NumPy, pandas, SciPy, RDKit, scanpy,
  Biopython, PyTorch on the CPU and some 450 more), read-only. Its TeX (`pdflatex`,
  `xelatex`, `latexmk`) and `pdftoppm` are on your PATH too.
- **A skill that installs its own packages has them already**, at the versions its SKILL.md
  pins, each in an environment of its own under `{install}/envs/` (read-only). Where the skill
  says to make a virtual environment and `uv pip install` or `pip install` into it, skip both
  and use that environment's programs instead:

  | Skill | Use |
  | --- | --- |
  | adaptyv | `{install}/envs/adaptyv/bin/python` (adaptyv-sdk at its commit) |
  | alphagenome | `{install}/envs/alphagenome/bin/python` |
  | benchling-integration | `{install}/envs/benchling/bin/python` (benchling-sdk 1.25.0, Biopython) |
  | dnanexus-integration | `{install}/envs/dnanexus/bin/dx` and `.../bin/python` (dxpy 0.415.0) |
  | esm | `{install}/envs/esm/bin/python` (esm 3.4.1.post1) |
  | exa-search | `{install}/envs/exa/bin/python` and `.../bin/dotenv` |
  | hypogenic | `{install}/envs/hypogenic/bin/python`, its commands in the same folder |
  | lamindb | `{install}/envs/lamindb/bin/python` and `.../bin/lamin` |
  | modal | `{install}/envs/modal/bin/python` and `.../bin/modal` |
  | paperclip | `{install}/envs/paperclip/bin/paperclip` |
  | pyzotero | `{install}/envs/pyzotero/bin/python` |
  | tamarind | `{install}/envs/tamarind/bin/python`, its CLI in the same folder |
  | transformers | `{install}/envs/transformers/bin/python` (Transformers 5.18, PyTorch on the CPU) |
  | waypoint-bio | `{install}/envs/waypoint/bin/python` |
  | hugging-science | `{install}/envs/transformers/bin/python` (its pins, with gradio-client) |
  | cirq | `{install}/envs/cirq-google/bin/python` for cirq-google (Google's devices) |
  | pennylane | `{install}/envs/pennylane/bin/python` for its device plugins (Qiskit, Cirq, IonQ, Braket) |
  | citation-management | `{install}/envs/scholarly/bin/python` for its Google Scholar search |
  | 13c-metabolic-flux | `{install}/envs/mfa/bin/python` (mfapy at its commit, NLopt) |
  | deeptools | `{install}/envs/deeptools/bin/` (deepTools 4.0.0 and its commands) |
  | etetoolkit | `{install}/envs/ete/bin/python` (ete4 4.4.0 with its rendering) |
  | flowkit | `{install}/envs/flowkit/bin/python` (FlowKit 1.3.2) |
  | histolab | `{install}/envs/histolab/bin/python` (histolab 0.7.0, OpenSlide; Python 3.10) |
  | opentrons-integration | `{install}/envs/opentrons/bin/python` and `.../bin/opentrons_simulate` |
  | phylogenetics | `{install}/envs/phylo/bin/python` (ete3 3.1.3, PyQt5) |
  | pyhealth | `{install}/envs/pyhealth/bin/python` (PyHealth 2.1.0) |
  | pytdc | `{install}/envs/pytdc/bin/python` (PyTDC 1.1.15; Python 3.11) |
  | scvelo | `{install}/envs/velocity/bin/python` (scVelo 0.3.4 with its pins) |
  | scvi-tools | `{install}/envs/scvi/bin/python` (scvi-tools 1.5.1, scanpy 1.12.4) |
  | tellurium | `{install}/envs/tellurium/bin/python` (Tellurium 2.2.13.1 and its libraries) |
  | torchdrug | `{install}/envs/torchdrug/bin/python` (TorchDrug 0.2.1, PyTorch 2.0; Python 3.10) |
  | datalad | `{install}/envs/datalad/bin/datalad` (DataLad 1.6.5, with git-annex in the same folder) |
  | timesfm-forecasting | `{install}/envs/timesfm/bin/python` (TimesFM 3.0.2 with PyTorch); load its checkpoints from `{install}/models/timesfm-2.5-200m-pytorch` (or `.../timesfm-3.0-pytorch`) in place of the Hugging Face name: they are pinned and installed, nothing is downloaded |
  | vaex | `{install}/envs/vaex/bin/python` (vaex-core 4.19.0, vaex-hdf5, vaex-viz, vaex-ml) |
  | transformers' ONNX export | `{install}/envs/waypoint/bin/python` (optimum-onnx needs Transformers 4.57) |

  The optional plugins and companions other skills add (Qiskit's add-ons and IBM Runtime,
  Cirq's IonQ, AQT and Pasqal plugins, bbknn, pingouin, lifelines, the spike sorters, the BIDS
  converters, pydicom's decoders, mlflow, captum, sb3-contrib, mp-api and more) are already
  importable from `python3` itself.

  Nothing is installed from PyPI while it runs: a package that is in none of these is not
  available here, so say which and carry on without it.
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
