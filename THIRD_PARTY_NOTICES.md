# Third-party notices

Haskap itself is under the MIT License ([`LICENSE`](LICENSE)). The
components below are under their own licences.

## Included in this repository

**OpenHands Software Agent SDK**, in `vendor/openhands-sdk/`.
Copyright (c) 2026 OpenHands contributors. MIT License; the full text is in
[`vendor/openhands-sdk/LICENSE`](vendor/openhands-sdk/LICENSE). Source:
https://github.com/OpenHands/software-agent-sdk at the commit recorded in
[`vendor/.upstream-sha`](vendor/.upstream-sha). The files are unchanged. The
upstream project's tests, examples, CI configuration and developer files are
moved to `vendor/openhands-sdk/development/`, which is not part of the release
archive.

**Manrope** (variable font, weights 200 to 800), in `harness/ui/assets/fonts/`.
Copyright 2018 The Manrope Project Authors. SIL Open Font License 1.1; the
full text is in [`harness/ui/assets/fonts/OFL.txt`](harness/ui/assets/fonts/OFL.txt).
Source: https://github.com/googlefonts/manrope (via the Google Fonts
repository, version 4.505), subset to Latin characters as WOFF2. The Haskap
AI wordmark is set in Manrope ExtraBold and converted to outlines.

## Installed, not included

`./setup.sh` downloads these from their publishers on the computer where
Haskap is installed. They are not in this repository. Each is used under its
own licence, which is installed with it. The licence names below are what each
package declares.

| Component | Version | Source | Licence |
|---|---|---|---|
| Python packages in `requirements.lock` (194) | pinned there | PyPI | each package's own, in `.venv/lib/python3.12/site-packages/*.dist-info/` |
| uv | `config/toolchains.yaml` | github.com/astral-sh/uv releases | Apache-2.0 or MIT |
| Python 3.12 (when the computer has none) | chosen by uv | python-build-standalone, through uv | Python Software Foundation License, with the licences of its bundled components (`lib/python3.12/LICENSE.txt`) |
| Node.js | `config/toolchains.yaml` | nodejs.org | MIT, with the licences of its bundled components (`LICENSE` in its folder) |
| Codex | `config/toolchains.yaml` | npm, `@openai/codex` | Apache-2.0 |
| Kimi Code CLI | `config/toolchains.yaml` | npm, `@moonshot-ai/kimi-code` and the dependencies in `config/kimi-code/package-lock.json` | MIT; its dependencies, each its own |
| Claude Code | `config/toolchains.yaml` | npm, `@anthropic-ai/claude-code-linux-x64` (x86-64) or `@anthropic-ai/claude-code-linux-arm64` (ARM64) | Anthropic's own licence (`LICENSE.md` in the package); not open source |
| pnpm | `config/toolchains.yaml` | npm, `pnpm` | MIT |
| Google Chrome | current stable | Google's apt repository | Google's terms of service |
| Caddy (only when the HTTPS gateway is turned on) | `caddy:2` image | Docker Hub | Apache-2.0 |
| The CAD tools | `config/toolchains.yaml` | built here: see [The CAD tools](#the-cad-tools) | permissive only: see below |
| The document readers | `config/documents/readers.txt` | PyPI wheels: see [The document readers](#the-document-readers) | permissive only: see below |
| git (only where the computer's git is older than 2.45.1) | `config/toolchains.yaml` | kernel.org source tarball, built here | GPL-2.0: see below |

git is GPL-2.0. Haskap uses it only as a separate program that it starts. Where
the computer's git is too old, `./setup.sh` builds git from the unchanged
upstream source on that computer, into its own folder under the toolchains
folder. git is not in this repository or the release archive.

Python packages whose declared licence is not a permissive one (as read from
the installed metadata):

- `certifi`, `pathspec`: MPL-2.0. `orjson`: MPL-2.0 and (Apache-2.0 or MIT).
  `tqdm`: MPL-2.0 and MIT.
- `func-timeout` (through `openhands-tools`): LGPL-2 ("LGPLv2"). It is
  installed from PyPI unchanged and imported as a library; it is not in this
  repository or the release archive.
- `agent-client-protocol` (through `openhands-sdk`): its metadata declares no
  licence, but its wheel contains the full Apache License 2.0 text
  (`agent_client_protocol-*.dist-info/licenses/LICENSE`).

Not installed: `lmnr-claude-code-proxy` ("LicenseRef-Proprietary", Laminar's
Terms of Service). `lmnr`, an OpenHands SDK dependency, requires it, but uses
it only for its Claude Agent SDK instrumentation, which Haskap does not
install. It is listed in [`config/lock-excludes.txt`](config/lock-excludes.txt),
so `requirements.lock` and `./setup.sh` leave it out.

## The CAD tools

`./setup.sh` builds the CAD tools on the computer where Haskap is installed,
as part of every installation, from the sources `config/toolchains.yaml` and
`config/cad/` pin, into their own folder under the toolchains folder (never
`.venv`). They are not in this repository or the release archive. Every
component is under a permissive licence; `harness/cad/licences.py` checks the
installed folder for OCCT libraries, `libquadmath`, `libgfortran`, OpenBLAS,
GPL, LGPL, MPL and OFL texts and fonts, and nothing is installed when it finds
one.

| Component | Version | Source | Licence |
|---|---|---|---|
| smlibpy | 0.3.5 | PyPI source distribution, the tree of tag `v0.3.5` (commit `316514b`), built here; its bundled Lato font and its `mcp` module are removed before the build | MIT (AWV Informatik AG) |
| SMLib, SM_API and SmPyLib, compiled into smlibpy | NVIDIA usd-brep 1.0.0 (commit `c9c5979`), with the changed copies in smlibpy's `third_party/patches` | in smlibpy's source distribution | Apache-2.0; usd-brep's own notices are installed as `licences/usd-brep-THIRD_PARTY_NOTICES.md` |
| pybind11 headers, compiled into smlibpy | 3.1.0 | PyPI | BSD-3-Clause |
| numpy | 2.5.4 | PyPI source distribution, built here without BLAS and LAPACK | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| three-cad-viewer (model viewer), only its built files | 5.1.3 | npm, from `config/cad/viewer/package-lock.json` | MIT; its built files hold three 0.184.0 (MIT), n8ao 1.10.1 (ISC) and postprocessing 6.39.0 (Zlib), whose licences are installed beside it |

Not installed: the build tools in `config/cad/build-tools.txt` (cmake 4.4.4,
cython 3.3.0, meson 1.12.1, meson-python 0.22.1, ninja 1.13.2, packaging 26.3,
pathspec 1.1.1, pybind11 3.1.0, pyproject-metadata 0.12.1, scikit-build-core
1.1.1) are installed into a temporary environment for the build and removed
after it. pathspec is MPL-2.0; the others are Apache-2.0, BSD or MIT.

From the operating system: the C and C++ compiler (Ubuntu's `gcc` and `g++`)
and, for a system Python, its C headers (`python3.12-dev`), which `./setup.sh`
installs with apt for the build as it installs its other system packages; and
the C and C++ runtime libraries the CAD tools link (glibc, libstdc++, libgcc_s,
libm), as every Python on the computer does. They are the distribution's
packages under the distribution's licences; Haskap does not ship them.

smlibpy's `Text` has no default font: the font smlibpy bundles is under the
SIL Open Font License, so the CAD tools leave it out. Give `Text` a font file
to use it.

The CAD reference that `./setup.sh` builds in the CAD tools folder
(`reference/`) holds smlibpy's documentation for agents (from the installed
package), its user documentation and examples (copied from the checked source
distribution into `upstream/`), and its API as listed from the installed
package. They are smlibpy's (MIT, AWV Informatik AG): its `LICENSE` and
`NOTICE` are kept beside the index, and every entry names its source file.

## The document readers

`./setup.sh` installs the readers that the Documents tools use for PDF and
Excel files, as part of every installation, into their own folder under the
toolchains folder (never `.venv`). They are pure Python wheels, each checked
against the sha256 that `config/documents/readers.txt` pins, installed without
other dependencies. They are not in this repository or the release archive.
`harness/documents/install.py` checks the installed folder with the CAD tools'
licence scan and also refuses any compiled library; nothing is installed when
it finds one.

| Component | Version | Source | Licence |
|---|---|---|---|
| pypdf (PDF text) | 6.16.1 (the version `requirements.lock` pins) | PyPI wheel | BSD-3-Clause |
| openpyxl (Excel workbooks) | 3.1.5 | PyPI wheel | MIT |
| et-xmlfile (used by openpyxl) | 2.0.0 | PyPI wheel | MIT; it holds code from the Python standard library under the Python Software Foundation License, whose text it includes |

Word (.docx), OpenDocument (.ods) and CSV files, the SQL queries and the
charts use only the Python standard library (`sqlite3` with SQLite, which is
in the public domain) and Haskap's own code. The charts' PNG text is drawn
with Haskap's own stroke font; no font file is used.
