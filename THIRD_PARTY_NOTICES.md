# Third-party notices

Haskap itself is under the Apache License 2.0 ([`LICENSE`](LICENSE)). The
components below are under their own licences.

## Free and non-free

Haskap, and everything in this repository outside `nonfree_upstream/`, is open source.
Catalog entries in `nonfree_upstream/`, and binary-only programs such as Claude Code, are
not part of Haskap. Those in `nonfree_upstream/` are carried under their own licences,
which allow redistribution, but for Rowan's skill, whose terms do not: Haskap keeps only its
record, and each install fetches it from its original repository at the pinned commit.
Claude Code, and the publishers' own programs that some of them install (the Android SDK,
Burp Suite, CodeQL and SteamCMD), are downloaded from their publishers at
install and never carried.
Nothing in Haskap requires any of them. Every entry ships its licence text word for word, in
its upstream folder. Which licences are free is decided by one list,
`harness/entries/areas.py` ([Free and non-free entries](docs/entries.md#free-and-non-free-entries)).

## Included in this repository

**OpenHands Software Agent SDK** (openhands-sdk, openhands-tools, openhands-workspace and
openhands-agent-server, v1.63.1), in `system_upstream/openhands-sdk/`,
unmodified at the upstream commit its
[`.haskap-upstream.json`](system_upstream/openhands-sdk/.haskap-upstream.json) records, with a
hash of the whole tree checked by the test suite and before a release packs it. Copyright (c)
2026 OpenHands contributors. MIT License; the full text is in
`system_upstream/openhands-sdk/LICENSE`. Source: https://github.com/OpenHands/software-agent-sdk
at 722e5d403cf75d4e032b79296cfaf178f8678a93 (the v1.63.1 tag): its four package folders and
its top-level `LICENSE`, `README.md`, `pyproject.toml` and `.gitignore` (the upstream
project's tests, examples, CI configuration and developer files are not imported). The
repository keeps only the
record; `./setup.sh` fetches the copy, and the release archive and the Linux and Mac desktop
packages carry it.

**models.dev**, a snapshot of its model data in `config/models-dev.json` (the providers Haskap
connects to and some fields of each model: names, limits, prices, release dates), refreshed by
`scripts/models_dev_snapshot.py` and never fetched at runtime. Copyright (c) 2025 models.dev. MIT
License; the full text is in [`config/models-dev.LICENSE`](config/models-dev.LICENSE). Source:
https://models.dev/api.json (https://github.com/sst/models.dev), on the day the file records.

**Catalog entries**, each in `catalog_upstream/<id>/`, unmodified at the upstream commit its
`.haskap-upstream.json` records (with a hash of the whole tree, checked before
every install and by the test suite). Their dependencies are installed from the
adapter's hash-locked lockfile (`adapters/<id>_adapter/`), each under its own
licence.

- **mini-swe-agent** v2.4.6, in `catalog_upstream/mini-swe-agent/`. Copyright (c) 2025
  Kilian A. Lieret and Carlos E. Jimenez. MIT License; the full text is in
  [`catalog_upstream/mini-swe-agent/LICENSE.md`](catalog_upstream/mini-swe-agent/LICENSE.md). Source:
  https://github.com/SWE-agent/mini-swe-agent at
  a83fcae82d2a08f0ee0c688f9d137b3566c097f8.
- **pr-agent** v0.50.0, in `catalog_upstream/pr-agent/`. Copyright (c) 2026 The PR Agent. MIT
  License (its LICENSE was AGPL-3.0 until 2026-05-20 and Apache-2.0 until 2026-07-09; MIT at
  this release); the full text is in [`catalog_upstream/pr-agent/LICENSE`](catalog_upstream/pr-agent/LICENSE).
  Source: https://github.com/The-PR-Agent/pr-agent at
  e673a02076ce09a4726c3d0c3cc85780e59ca52b. Its 97 locked dependencies are all under
  open-source licences (MIT, Apache-2.0, BSD, MPL-2.0, PSF-2.0; html2text GPL-3.0-or-later),
  LiteLLM among them (MIT; no folder named enterprise/ is installed).
- **OpenHands** software-agent SDK v1.62.0 (openhands-sdk and openhands-tools), in
  `catalog_upstream/openhands/`. Copyright (c) 2026 OpenHands contributors. MIT License; the full text
  is in [`catalog_upstream/openhands/LICENSE`](catalog_upstream/openhands/LICENSE). Source:
  https://github.com/OpenHands/software-agent-sdk at
  504a88cab0fb48ee5226238ad7b8f1d865fa84a8. Its locked dependencies are all under open-source
  licences; left out of its installation are func-timeout (published only as a source
  archive, for the browser tool, which is not offered) and lmnr-claude-code-proxy (a
  proprietary module Laminar loads only beside the Claude Agent SDK).
- **goose** v1.59.1, the project's own release builds (downloaded at install, each checked by
  the sha256 GitHub records), with its source at
  e62a656f460d6399b34c747014d810727ff70b05 in `catalog_upstream/goose/`. Copyright Block, Inc. and the
  goose contributors. Apache License 2.0; the full text is in
  [`catalog_upstream/goose/LICENSE`](catalog_upstream/goose/LICENSE). Every crate its Cargo.lock names was
  checked at crates.io to be under an open-source licence
  (`adapters/goose_adapter/crate-licences.jsonl`).
- **Hermes Agent** v0.23.3, in `catalog_upstream/hermes-agent/` (everything but its tests, its
  desktop app, its website and its contributors' list). Copyright (c) 2025 Nous Research. MIT
  License; the full text is in
  [`catalog_upstream/hermes-agent/LICENSE`](catalog_upstream/hermes-agent/LICENSE). Source:
  https://github.com/NousResearch/hermes-agent at caafe5389ae585ef77387a962aee05b1bcf17029. Its
  113 locked dependencies (with its mcp, anthropic, edge-tts, messaging and fal extras) are all
  under open-source licences (MIT, Apache-2.0, BSD, ISC, MPL-2.0, PSF-2.0, MIT-CMU; edge-tts and
  python-telegram-bot LGPL-3.0), NVIDIA's NeMo Relay (Apache-2.0) among them; left out is psutil
  built from a git commit for Android only. Its environment is built on python-build-standalone's
  CPython 3.14.10 (release 20261026; PSF License, with the licences of the libraries it bundles in
  its own archive), pinned by sha256 in `config/toolchains.yaml` (entry_python_3_14) and
  downloaded when it is installed. Its computer use drives trycua's cua-driver 0.52.0 (MIT,
  https://github.com/trycua/cua), the build and sha256 its own package lock pins
  (`config/toolchains.yaml` cua_driver), downloaded when it is installed. The build tools of the
  extras its lock pins only as source are downloaded with it, each wheel by its pin (in its uv.lock,
  or `adapters/hermes_agent_adapter/build-tools.lock`): setuptools, wheel, pluggy, hatchling and
  tomlkit (MIT; setuptools' vendored packages carry their own licences), packaging
  (Apache-2.0 or BSD-2-Clause), cffi (MIT-0), pycparser (BSD-3-Clause), trove-classifiers
  (Apache-2.0) and pathspec (MPL-2.0). Those builds run on a pinned build toolchain downloaded
  with it (`config/toolchains.yaml` zig, cmake, ninja, each by sha256 for every platform): Zig
  0.17.1 (MIT; its bundled libc headers, libc++ and compiler-rt under their own permissive
  licences, LLVM's Apache-2.0 with LLVM Exceptions among them), Kitware's CMake 4.4.4
  (BSD-3-Clause) and Ninja 1.13.2 (Apache-2.0). The Python extras a person or a tool adds later
  come from its uv.lock alone, into its home (some built from their pinned source there), and are
  not part of Haskap.

**Chrome for Testing** 156.0.8078.80 (the browser Haskap's browser relay runs for an entry that
needs one: Hermes Agent, browser-use), Google's build for testing, from Playwright's CDN copy, the
builds and sha256 Hermes Agent's package lock pins (`config/toolchains.yaml` relay_browser, for
Linux x86-64 and ARM64 and macOS); downloaded when such an entry is installed, never bundled.
Chromium's BSD licence and the notices of its third-party code ship inside each archive.

**three.js** 0.184.0 (the 3D viewer of glTF results), in
`harness/ui/model3d_frame/three-0.184.0/`. Copyright 2010-2026 three.js authors.
MIT License; the full text is in
[`harness/ui/model3d_frame/three-0.184.0/LICENSE`](harness/ui/model3d_frame/three-0.184.0/LICENSE).
Seven files copied unchanged from the npm tarball
https://registry.npmjs.org/three/-/three-0.184.0.tgz (the integrity that
`config/cad/viewer/package-lock.json` pins), each pinned by sha256 in
`PINS.json` beside them and checked before it is served.

**webgl-noise** (the noise functions every page background shader is given), from
https://github.com/stegu/webgl-noise. Copyright (C) 2011 Ashima Arts (simplex noise) and
2011-2016 Stefan Gustavson (classic noise and others). MIT License; the full text is in
[`harness/ui/background_frame/webgl-noise-22434e0/LICENSE`](harness/ui/background_frame/webgl-noise-22434e0/LICENSE).
Its source (`LICENSE` and `src`) is pinned unmodified in `system_upstream/webgl-noise` at commit
22434e04d7753f7e949e8d724ab3da2864c17a0f; `src/noise3D.glsl` is copied unchanged beside the
background frame, pinned by sha256 in `PINS.json` and checked before it is served. The six
ready-made backgrounds (Aurora, Silk, Tide, Fog, Clouds, Northern lights) are Haskap's own
shaders written on it.

**pdf.js** 6.4.299 (the PDF viewer of PDF results), in
`harness/ui/pdf_frame/pdfjs-6.4.299/`. Copyright Mozilla Foundation. Apache
License 2.0; the full text is in
[`harness/ui/pdf_frame/pdfjs-6.4.299/LICENSE`](harness/ui/pdf_frame/pdfjs-6.4.299/LICENSE).
Two files (`pdf.min.mjs`, `pdf.worker.min.mjs`) copied unchanged from the npm
tarball https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-6.4.299.tgz
(integrity sha512-AVl138zALtfaAPvADulE0PZThbYzCBS79nL4pOSL/6Sm/4AH5A21BD9VHt97OlCuzJuCpmeZtAtkinisF4Vb1g==),
each pinned by sha256 in `PINS.json` beside them and checked before it is
served. The package ships no NOTICE file.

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
| Python packages in `requirements.lock` (220) | pinned there | PyPI | each package's own, in `.venv/lib/python3.12/site-packages/*.dist-info/` |
| uv | `config/toolchains.yaml` | github.com/astral-sh/uv releases | Apache-2.0 or MIT |
| Python 3.12 (when the computer has none) | chosen by uv | python-build-standalone, through uv | Python Software Foundation License, with the licences of its bundled components (`lib/python3.12/LICENSE.txt`) |
| Node.js | `config/toolchains.yaml` | nodejs.org | MIT, with the licences of its bundled components (`LICENSE` in its folder) |
| Codex | `config/toolchains.yaml` | npm, `@openai/codex` | Apache-2.0 |
| Kimi Code CLI | `config/toolchains.yaml` | npm, `@moonshot-ai/kimi-code` and the dependencies in `config/kimi-code/package-lock.json` | MIT; its dependencies, each its own |
| Claude Code | `config/toolchains.yaml` | npm, `@anthropic-ai/claude-code-linux-x64` (x86-64) or `@anthropic-ai/claude-code-linux-arm64` (ARM64); on a Mac `@anthropic-ai/claude-code-darwin-arm64` or `-darwin-x64` | Anthropic's own licence (`LICENSE.md` in the package); not open source |
| GitHub Copilot CLI | `config/toolchains.yaml` | npm, `@github/copilot-linux-x64` (x86-64) or `@github/copilot-linux-arm64` (ARM64); its binary checked against GitHub's release of the same version | GitHub's own "GitHub Copilot CLI License" (`LICENSE.md` in the package): install and run copies, no modification; not open source |
| pnpm | `config/toolchains.yaml` | npm, `pnpm` | MIT |
| Google Chrome | current stable | Google's apt repository | Google's terms of service |
| Caddy (only when the HTTPS gateway is turned on) | `caddy:2` image | Docker Hub | Apache-2.0 |
| The CAD tools | `config/toolchains.yaml`, `config/cad/requirements.txt` and `config/cad/licences.yaml` | official wheels and npm: see [The CAD tools](#the-cad-tools) | the declared upstream-component policy: see below |
| The document readers | `config/documents/readers.txt` and `config/cad/licences.yaml` | PyPI wheels: see [The document readers](#the-document-readers) | the same declared policy: see below |
| git (only where the computer's git is older than 2.45.1) | `config/toolchains.yaml` | kernel.org source tarball, built here | GPL-2.0: see below |
| FFmpeg (only on request: `./setup.sh install ffmpeg`) | `config/toolchains.yaml` | PyPI, `portable-ffmpeg-full` 0.5.0 (its `ffmpeg` program only) | GPL-3.0-or-later: see below |

Haskap's logo is drawn from one file, `harness/ui/assets/haskap-oss.svg` (Haskap's own,
Apache-2.0); every favicon and app icon is rendered from it by **resvg-py** 0.5.0
(https://github.com/baseplate-admin/resvg-py; Copyright (C) 2024 baseplate-admin; MIT, the
text in its `resvg_py-0.5.0.dist-info/licenses/LICENSE`), a Python binding of **resvg**
(https://github.com/linebender/resvg; MIT OR Apache-2.0). It is pinned in `requirements.lock`
by hash and installed from PyPI as an abi3 wheel (manylinux x86-64 and ARM64, macOS, Windows)
that needs no system library, not redistributed. The Rust crates compiled into it are listed
with their licences in the wheel's `sboms/resvg_py.cyclonedx.json`: MIT, Apache-2.0, Zlib,
BSD-2-Clause, BSD-3-Clause, Unlicense, 0BSD and Unicode-3.0 (or a choice among them), all
permissive.

A run of Codex CLI's extracted agent copies three pure-Python packages from
`requirements.lock` into that run's folder, unchanged: Jinja2 and MarkupSafe
(BSD-3-Clause) and PyYAML (MIT). Their licences are in their `*.dist-info/`
folders, as above.

git is GPL-2.0. Haskap uses it only as a separate program that it starts. Where
the computer's git is too old, `./setup.sh` builds git from the unchanged
upstream source on that computer, into its own folder under the toolchains
folder. git is not in this repository or the release archive.

FFmpeg 9.0.2 (n9.0.2-39-g7adfbe40dc) is FFmpeg-Builds' static GPL build (autobuild
2026-10-31-12-59, linux64 and linuxarm64), as the `portable-ffmpeg-full` 0.5.0 wheel
(https://github.com/mrkbac/portable-ffmpeg) publishes it on PyPI; its `ffmpeg` is byte for byte
the one in FFmpeg-Builds' archive. It is GPL-3.0-or-later, with the bundled libraries' own
licences. Haskap starts it only as a separate program, to take still frames of a video result.
Its licence (`FFmpeg-GPL-3.0.txt`) and `SOURCE.txt` are installed with it. `SOURCE.txt` names
the complete corresponding source: the FFmpeg source, the build scripts and patches and every
bundled library's source archive, published with the wheel's release at
https://github.com/mrkbac/portable-ffmpeg/releases/tag/ffmpeg-9.0.2-1. FFmpeg's own source at
commit 7adfbe40dc is also at https://git.ffmpeg.org/ffmpeg.git, and pinned unmodified in
`system_upstream/ffmpeg` (https://github.com/FFmpeg/FFmpeg at
7adfbe40dcde598f93a6963d2f7b22cd75202ccc; LGPL-2.1-or-later AND GPL-2.0-or-later as source,
its licence texts in `LICENSE.md` and the `COPYING.*` files; the repository keeps its record).
FFmpeg is not in this
repository or the release archive. VideoLingo and Podcastfy install their FFmpeg and FFprobe
from the same wheel.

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

On a Mac, the Haskap app installs uv, Node.js, Codex and Claude Code from
their macOS builds (`darwin-arm64` or `darwin-x64` in `config/toolchains.yaml`),
under the same licences as above. Codex's macOS package also carries its own
voice-runtime libraries (GStreamer, GLib, libffi, Opus, PCRE2, zlib and
proxy-libintl) with their licence texts in
`package/vendor/<target>/codex-resources/voice/licenses/` (LGPL-2.1 for the
GStreamer and GLib libraries, which are separate dynamically loaded files).
On a Mac, Google Chrome is installed from Google's signed, notarized disk image
(see `browser:` in `config/toolchains.yaml`; Google's terms of service apply);
Tectonic and Mermaid CLI install as on Linux from their Mac pins, and Graphviz is
not installed.

## Bundled in the Haskap Mac app

The Electron Mac app (`desktop/electron`, built on macOS) carries its own
Python, so it needs no Homebrew or system Python. These are inside
`Haskap.app/Contents/Resources/runtime/`, listed with every file's sha256 in
`RUNTIME-MANIFEST.json` there. Nothing in them is modified.

| Component | Version | Source | Licence |
|---|---|---|---|
| CPython, as python-build-standalone's relocatable `install_only_stripped` build | `python_runtime` in `config/toolchains.yaml` (3.12.16, release 20261026) | github.com/astral-sh/python-build-standalone releases, checked against the release's `SHA256SUMS` | Python Software Foundation License 2.0 (`python/lib/python3.12/LICENSE.txt`). The build statically links third-party libraries (OpenSSL, SQLite, XZ, zlib, bzip2, libffi, Tcl/Tk and others), each under its own licence; python-build-standalone lists them in the `PYTHON.json` of its full release archives (not in the `install_only` archive). A release build should copy those texts into the app; this development build does not yet |
| Python packages in `requirements.lock` (220, less those in `config/lock-excludes.txt`) | pinned there | PyPI, each checked against its hash by the pinned uv | each package's own, in `python/lib/python3.12/site-packages/*.dist-info/`; the non-permissive ones are listed above |
| OpenHands Software Agent SDK packages | `system_upstream/openhands-sdk` (722e5d403cf7, v1.63.1) | built from the pinned upstream copy in this checkout | MIT |

The uv that installs the packages is used at build time only and is not in the
app. Electron and its Chromium are under their own licences, which
electron-builder places in the app's `Contents/Resources` (`LICENSE.electron.txt`,
`LICENSES.chromium.html`).

## The CAD tools

`./setup.sh` installs the CAD tools into their own folder under the toolchains
folder (never `.venv`), from official, unmodified PyPI wheels for the machine.
The complete transitive lock is `config/cad/requirements.txt`: every distribution
and offered artifact has a pinned sha256 and installation requires hashes and
binary wheels. Nothing is vendored into the repository or release archive.

`config/cad/licences.yaml` declares the installation policy. Permissive licences
are allowed freely. Weak copyleft, OFL fonts and named runtime exceptions are
allowed for unmodified upstream components used as separate programs or
dynamically linked libraries. Plain GPL/AGPL and unknown licences are blocked
with the exact item named. This is Haskap's installation policy, not legal advice.
Upstream fonts and licence texts are kept; `licences/notices.json` lists every
installed distribution and its retained text files.

| Component | Version | Source | Licence |
|---|---|---|---|
| build123d | 0.13.0 | PyPI wheel; its checked source distribution supplies documentation and examples only | Apache-2.0 |
| bd_warehouse and bd_materials | 0.4.0 and 0.2.5 | PyPI wheels | Apache-2.0, both |
| cadquery-ocp-novtk and cadquery-ocp-proxy (OCP bindings) | 8.0.1.1.0 | PyPI wheels; no-VTK build | Apache-2.0 |
| Open CASCADE Technology (OCCT), in the OCP wheel | 8.0.1 | bundled in cadquery-ocp-novtk | LGPL-2.1 with the Open CASCADE exception |
| numpy, scipy and scikit-learn | 2.5.4, 1.18.1 and 1.9.1 | PyPI wheels in the complete lock | BSD-3-Clause and their own bundled-component notices |
| three-cad-viewer (model viewer), only its built files | 5.1.3 | npm, from `config/cad/viewer/package-lock.json` | MIT; its built files hold three 0.184.0 (MIT), n8ao 1.10.1 (ISC) and postprocessing 6.39.0 (Zlib), whose licences are installed beside it |

The remaining transitive packages keep their own declared licences and texts.
The lock and scan cover all 59 distributions, not only this summary. certifi's
MPL-2.0, Pillow's MIT-CMU, OFL fonts, and the numerical wheels' OpenBLAS and
GNU Fortran/quadmath runtimes are evaluated on their own declarations, not
covered by build123d's Apache-2.0 notice or treated as part of the OCCT exception.
The GNU runtime components retain the GCC Runtime Library Exception. Native
libraries stay separate and dynamically linked; unknown native libraries remain
blocked.

**OCCT relinking.** The Open CASCADE exception permits use of the OCCT library
under LGPL-2.1 with its additional conditions; it is not a blanket LGPL or GPL
waiver. OCP and the OCCT shared libraries remain replaceable by the user: the
installer keeps them as separate `.so` files in the CAD tools folder rather than
statically linking them into Haskap. To relink, install a compatible OCP/OCCT
wheel set in a separate folder, verify its checksums and the Open CASCADE
licence/exception, and replace the corresponding OCP and `libTK*` files while
preserving the Python/native ABI. Haskap does not distribute an alternate build
in this pass. The complete OCCT licence and exception must accompany any such
replacement.

The CAD reference in `reference/` holds the installed build123d API, its checked
Apache-2.0 documentation and examples in `catalog_upstream/`, Haskap's recipes and the
parametric block registry. The source distribution's `LICENSE` is kept beside
the index, and every entry names its source. The block library uses local code
and standard dimension tables only; it does not fetch parts or data from online
catalogues.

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
| pypdf (PDF text) | 7.1.1 (the version `requirements.lock` pins) | PyPI wheel | BSD-3-Clause |
| openpyxl (Excel workbooks) | 3.1.5 | PyPI wheel | MIT |
| et-xmlfile (used by openpyxl) | 2.0.0 | PyPI wheel | MIT; it holds code from the Python standard library under the Python Software Foundation License, whose text it includes |

Word (.docx), OpenDocument (.ods) and CSV files, the SQL queries and the
charts use only the Python standard library (`sqlite3` with SQLite, which is
in the public domain) and Haskap's own code. The charts' PNG text is drawn
with Haskap's own stroke font; no font file is used.

## The writing and diagram tools

`./setup.sh install writing` installs pinned offline tools into their own
folder under the toolchains folder (never `.venv`). Tectonic 0.17.0 is MIT;
Graphviz 16.1.0 is EPL-2.0; Mermaid CLI 12.2.0 and Puppeteer 25.18.1 are MIT.
M4 1.4.20 and Bison 3.8.2 are GPL-3.0 and are used only as separate build
programs; Flex 2.6.4 is BSD-2-Clause. Their official source archives and
Graphviz's are pinned by SHA-256 and built in user space. M4 applies the reviewed
`config/writing/m4-1.4.20-glibc-2.42.patch`, which only removes colliding glibc
macros before M4's own declarations. The Mermaid production lockfile pins the
complete dependency graph and is checked by digest.
`licences/notices.json` lists these components and their retained licence texts.
Graphviz's `dot_builtins` links its core SVG/layout plugins directly. Its
PostScript output is converted to PDF offline by the host's `ps2pdf`
(Ghostscript, AGPL, a separate program); setup requires that converter and
keeps Mermaid as fallback only when the Graphviz path is genuinely unavailable.
None of these tools is in the repository or release archive.

The local template skeletons in `config/writing/templates/` are Haskap's own.
Their TeX classes come from the warmed offline bundle: IEEEtran, elsarticle
and acmart are LPPL-1.3c; Springer LNCS is CC BY 4.0; the plain arXiv skeleton
uses the standard LPPL article class. The bundle also holds third-party fonts
and packages under their own licences, including LPPL, OFL and permissive
font licences, which remain with that bundle. No publisher template file is
vendored into this repository.

## Voice input (installed on request)

Voice input installs, on request:

* sherpa-onnx and sherpa-onnx-core 2.0.3 (Apache-2.0, k2-fsa). These bundle ONNX Runtime
  (MIT) and ALSA libasound (LGPL-2.1, as an unmodified shared library).
* OpenAI Whisper base weights (MIT), as exported to ONNX by k2-fsa
  (huggingface.co/csukuangfj/sherpa-onnx-whisper-base).

The installer checks itself on a clip from LibriSpeech (CC-BY-4.0, Panayotov et al.,
openslr.org/12), which it downloads; Haskap does not distribute it.

Settings, Voice and look downloads, only when the person presses Download, each pinned by its
sha256 in `config/toolchains.yaml` (voice.choices, voice.denoise):

* OpenAI Whisper tiny, small, medium, large-v3 and large-v3-turbo weights (MIT,
  github.com/openai/whisper), as exported to ONNX with int8 weights by k2-fsa
  (huggingface.co/csukuangfj/sherpa-onnx-whisper-tiny, -small, -medium, -large-v3 and -turbo).
* Parakeet Ultra (CC-BY-4.0, Moondream, a post-training of NVIDIA's parakeet-tdt-0.6b-v3,
  huggingface.co/moondream/parakeet-ultra), as exported to ONNX by k2-fsa
  (huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-ultra-int8).
* GTCRN, the speech-enhancement model behind "Clean up background noise first" (MIT,
  Copyright (c) 2024 Rong Xiaobin, github.com/Xiaobin-Rong/gtcrn), as exported to ONNX by k2-fsa
  (gtcrn_simple.onnx, huggingface.co/csukuangfj/speech-enhancement-models). Its licence is
  checked against Haskap's licence policy before it is downloaded. It cleans only what the
  person says, before the speech model writes it down.
* DPDFNet, DPDFNet 2, DPDFNet 4 and DPDFNet 8, the other noise-removal models one may pick for
  "Clean up background noise first" (Apache-2.0, Ceva Inc., github.com/ceva-ip/DPDFNet; the
  16 kHz ONNX files from huggingface.co/Ceva-IP/DPDFNet, whose model card names the
  Apache-2.0 licence). Each is downloaded only when the person presses its Download, and its
  licence is checked against Haskap's licence policy first.

Voice calls install, the first time a call starts, and speak with the same sherpa-onnx:

* Kokoro-82M v1.0 weights and voices (Apache-2.0, hexgrad), as exported to ONNX with int8
  weights by k2-fsa (huggingface.co/csukuangfj/kokoro-int8-multi-lang-v1_0, whose LICENSE
  is the Apache License 2.0), with its US English lexicon, made by sherpa-onnx's scripts from
  hexgrad/misaki's dictionaries (Apache-2.0). sherpa-onnx 2.0 reads it with no espeak-ng.
* Silero VAD (MIT, snakers4/silero-vad), the copy sherpa-onnx's examples use
  (huggingface.co/csukuangfj/vad).
* Pipecat Smart Turn v3 (BSD-2-Clause, Copyright (c) 2024-2025, Daily), a semantic end-of-turn
  model built on OpenAI's Whisper tiny encoder (MIT). The int8 CPU build
  (smart-turn-v3.2-cpu.onnx) from huggingface.co/pipecat-ai/smart-turn-v3 at commit f766f81d;
  its source is pinned, unmodified, in `system_upstream/smart-turn` (github.com/pipecat-ai/smart-turn).
  It tells the call when a pause is really the end of a turn so the person is not cut off
  mid-sentence; it augments Silero VAD and is never required.
* To run Smart Turn (sherpa-onnx exposes no generic session for it), ONNX Runtime 1.23.2 (MIT,
  microsoft/onnxruntime) and NumPy 2.5.5 (BSD-3-Clause), pinned as wheels by their sha256 in
  `config/voice/requirements.txt`; their wheels cover the same platforms as the speech engine, so
  they install with it wherever the voice call runs.

A call's stage installs, the first time it is shown, each project's own published build,
unmodified, pinned by its npm tarball's sha256 (`config/toolchains.yaml`, voice.stage); their
sources are pinned, unmodified, in `system_upstream/`:

* Excalidraw 0.17.6 (MIT, Excalidraw), https://github.com/excalidraw/excalidraw; its source
  (`LICENSE`, `package.json` and `src/packages/excalidraw`) in `system_upstream/excalidraw` at
  commit 0dbd2a39319d41fda37b2945dea0dcbd58d6a564 (the v0.17.6 tag). Its build carries the
  licences of what it bundles in `excalidraw.production.min.js.LICENSE.txt`, kept with it.
* React and ReactDOM 18.3.1 (MIT, Meta Platforms), their UMD builds, which Excalidraw's build
  loads.
* reveal.js 6.0.2 (MIT, Hakim El Hattab and contributors), https://github.com/hakimel/reveal.js,
  with its Markdown plugin (which bundles marked, MIT); its `dist`, `LICENSE` and
  `package.json` in `system_upstream/reveal-js` at commit
  75dff6f515d2d08df0c32cf2b7328b89425c6f25 (the 6.0.2 tag).

The voice engine's source, sherpa-onnx v2.0.3 (Apache-2.0, https://github.com/k2-fsa/sherpa-onnx),
is pinned unmodified in `system_upstream/sherpa-onnx` at commit
38016c6e0622e90bf417c35e8b47e0eb805af417 (the v2.0.3 tag); the repository keeps its record. Its
LICENSE is the Apache License 2.0 text with the template copyright line only; the project names
k2-fsa as its publisher.

## Machines (installed on request)

`./setup.sh install incus` and `./setup.sh install ansible` install the two programs that place
a run's steps on another computer ([Machines](docs/machines.md)). Each is run as a separate
program from its own folder under the toolchains, never imported, and neither is in this
repository or the release archive. Their sources are pinned, unmodified, in `system_upstream/`
(the repository keeps each record).

* **Incus** 7.0.2 (LTS), Apache-2.0, https://github.com/lxc/incus; its source in
  `system_upstream/incus` at commit 01f81e5e607bbb5818410318e4b3496ad1820824 (the v7.0.2 tag).
  Its `COPYING` is the Apache License 2.0 text with the template copyright line only; its
  `AUTHORS` says the list of authors is in the commit history and file headers. Haskap installs
  only its client, the release's static `bin.linux.incus.x86_64` (or `.aarch64`), pinned by size
  and sha256 in `config/toolchains.yaml` (incus). A machine's own Incus is installed by its
  owner from the distribution's packages or Zabbly's LTS 7.0 repository, never by Haskap.
* **ansible-core** 2.22.0, GPL-3.0-or-later, https://github.com/ansible/ansible. Its `COPYING`
  is the GPL-3.0 text, with no project copyright line; some of its files are under the licences
  in its `licenses/` folder (Apache-2.0, BSD-3-Clause, BSD-2-Clause, MIT, PSF). Its source in
  `system_upstream/ansible-core` at commit 9fe1b576a1087230f3748d0fdb2ee0284ca6b5f8 (the v2.22.0
  tag). Installed from PyPI with uv by hash (`config/machines/ansible-requirements.txt`, wheels
  only) on python-build-standalone's CPython 3.13.16 (PSF License), with cffi (MIT),
  cryptography (Apache-2.0 OR BSD-3-Clause), Jinja2 and MarkupSafe (BSD-3-Clause), packaging
  (Apache-2.0 OR BSD-2-Clause), pycparser (BSD-3-Clause), PyYAML (MIT) and resolvelib (ISC).

## This Mac's Linux VM (the Mac app, installed on request)

The Mac app sets its Linux VM up only when the person asks ([Machines](docs/machines.md#this-macs-linux-vm)).
Neither program is in this repository or the release archive; each is downloaded then, pinned
by size and sha256 in `config/toolchains.yaml` (`vfkit`, `mac_vm_image`), and run unmodified.

* **vfkit**, Apache-2.0, https://github.com/crc-org/vfkit: the release's own `vfkit` file, run
  as a separate program; it starts the VM on Apple's Virtualization.framework.
* **Debian 13** (trixie), the `genericcloud` image from https://cloud.debian.org/images/cloud/:
  the guest system, under its packages' own licences (https://www.debian.org/legal/licenses/),
  with cloud-init (Apache-2.0 or GPL-3.0). The packages its first boot installs (bubblewrap,
  Xvfb, Python and the like) come from Debian's own archive.

## Local models (installed on request)

Nothing here is installed until the person says "Yes, I want to use local models" in
Settings, Models, Local model, and then installs one runtime and downloads models for it. Each
is downloaded from its publisher, pinned by its sha256 in `config/toolchains.yaml`
(local_models); Haskap does not distribute any of them. A model's licence is checked against
Haskap's licence policy (`config/cad/licences.yaml`) before it is downloaded.

Runtimes (one, the person's choice):

* llama.cpp v1.0.0 (build b12359), its official CPU release build for Linux x86-64 and ARM64
  (MIT, Copyright (c) 2023-2026 The ggml authors, https://github.com/ggml-org/llama.cpp); its
  `LICENSE` is in the installed folder.
* Ollama 0.40.17, its official Linux release (MIT, Copyright (c) Ollama,
  https://github.com/ollama/ollama). Its archive carries the licences of what it bundles
  (llama.cpp, ggml, GGML vendors, MLX, XGrammar, fmt, picojson, cpp-httplib, DLPack, Go) in
  `lib/ollama/`, and GCC's libgomp (GPL-3.0 with the GCC Runtime Library Exception) as a shared
  library.
* vLLM 0.33.0 (Apache-2.0, https://github.com/vllm-project/vllm), in a Python environment of its
  own from the hash-locked `config/local_models/vllm-x86_64.txt` (or `-aarch64.txt`), offered
  only with an NVIDIA graphics card. That environment carries NVIDIA's CUDA libraries (the
  `nvidia-*` and `cuda-*` packages), under NVIDIA's own licence, which is not free software:
  vLLM is "contrib" (free, needing non-free parts). Each installed package's licence is listed
  in the environment's `dist-info` folders.

Models (each only when the person presses its Download):

* Qwen3.5 0.8B, 4B and 9B, Qwen3-Coder 30B-A3B and Qwen3.6 35B-A3B (Apache-2.0, Alibaba's Qwen
  team): GGUF files from huggingface.co/ggml-org (Qwen3.5-0.8B-GGUF, Qwen3.5-4B-GGUF,
  Qwen3-Coder-30B-A3B-Instruct-GGUF, Qwen3.6-35B-A3B-GGUF), Ollama's library (qwen3.5,
  qwen3-coder, qwen3.6), and the original weights from huggingface.co/Qwen (Qwen3.5-0.8B, -4B,
  -9B).
* Granite 4.2 8B (Apache-2.0, IBM): huggingface.co/ibm-granite/granite-4.2-8b-GGUF and Ollama's
  library (granite4.2).
* gpt-oss 20B (Apache-2.0, OpenAI, with OpenAI's usage policy beside it): huggingface.co/ggml-org/
  gpt-oss-20b-GGUF, Ollama's library (gpt-oss) and huggingface.co/openai/gpt-oss-20b.

## Tool search (installed by setup)

Tool search, Haskap's search over the skills of its catalog's entries, installs (`./setup.sh`,
or `./setup.sh install tool-search`; not with --required-only) into its own folder under the
toolchains, each file checked by its sha256 (config/toolchains.yaml, tool_search):

* Qwen3-Embedding-0.6B (Apache-2.0, Alibaba Cloud's Qwen team), at Hugging Face revision
  97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3 (huggingface.co/Qwen/Qwen3-Embedding-0.6B), used
  unmodified. Its repository declares the licence in its model card and carries no licence
  file, so the installer ships the Apache License 2.0 text (Copyright 2024 Alibaba Cloud) from
  its base model, Qwen/Qwen3-0.6B-Base, at revision da87bfb608c14b7cf20ba1ce41287e8de496c0cd,
  beside the weights as model/LICENSE, with the model card (model/README.md). Under
  harness/entries/areas.py the model is free (Apache-2.0, main).
* PyTorch 2.15.0, CPU build (BSD-3-Clause; its wheel declares Apache-2.0, Apache-2.0 WITH
  LLVM-exception, BSD-2-Clause, BSD-3-Clause, BSL-1.0, ISC, MIT and Zlib for the libraries it
  bundles), with its dependencies typing-extensions (PSF-2.0), filelock (MIT), fsspec
  (BSD-3-Clause), Jinja2 and MarkupSafe (BSD-3-Clause), NetworkX (BSD-3-Clause), SymPy
  (BSD-3-Clause) and mpmath (BSD-3-Clause); Hugging Face tokenizers and safetensors
  (Apache-2.0). Each wheel's licence texts stay in its folder, listed in the folder's notices
  file.

The model runs on Haskap's own forward pass (harness/tool_search/driver.py), not on Hugging
Face Transformers. The lines search reads beside each skill (data/tool_search/expansions.json)
are Haskap's own, written from the skills' descriptions.

## Catalog entries: research

* **ShinkaEvolve** 0.0.8 (https://github.com/SakanaAI/ShinkaEvolve, commit
  7ab55d7254d2732b26d9c30dde23ab777de631cb). Copyright Sakana AI. Apache-2.0. Run unmodified
  from catalog_upstream/shinka-evolve, on the wheels `adapters/shinka_evolve_adapter/requirements.lock`
  pins (Hydra 1.4.0rc3 and OmegaConf 2.4.1rc2 in place of its declared Hydra 1.3.2, whose
  antlr dependency is published only as source; both BSD-3-Clause). Installed from PyPI, not
  redistributed. Its W&B logging stays off and it fetches no price table.
* **promptfoo** 0.125.1 (https://github.com/promptfoo/promptfoo, commit
  8569e72ed6cf7737082a6042be8d925e40f9739d). Copyright Ian Webster and the promptfoo
  contributors. MIT. Run unmodified from its npm release with the 685 packages
  `adapters/promptfoo_adapter/package-lock.json` pins (among them libsql's Linux build, MIT, and
  esbuild's, MIT). Installed from the npm registry, not redistributed. Its telemetry, update
  check, sharing and remote generation are off by its own settings.
* **AI-Scientist-v3** (https://github.com/SakanaAI/AI-Scientist-v3, commit
  df8313889a004f8a44a472e19a833cd547bb828a, its main branch; it has no tags or releases).
  Copyright 2026 Sakana AI. Apache-2.0 (LICENSE). Kept unmodified in
  catalog_upstream/ai-scientist-v3 (its source, apps, configs, examples, scripts, README,
  CITATION.cff and LICENSE) and run from there, on the 78 wheels
  `adapters/ai_scientist_v3_adapter/requirements.lock` pins, installed from PyPI by hash and not
  redistributed, each under its own licence. Its agents are Haskap's pinned Claude Code, through
  the Headless CLI (@roberttlange/headless, Apache-2.0,
  https://github.com/RobertTLange/headless-cli at commit
  93cd9b06b85f848af1308c41e018991b33907c5e, the commit AI-Scientist-v3 pins), downloaded with
  the npm packages its package-lock.json pins (each under its own licence) and run on Node
  24.21.0 (MIT), each by sha256, not redistributed. It is free, but needs Claude Code, which is
  not ("contrib"). Not listed in the catalog.

**GPT Researcher**

* Source: https://github.com/assafelovic/gpt-researcher, commit
  0957c301ed06c2a5857b834358c7227c739041d4 (v3.7.0).
* Copyright Assaf Elovic and contributors.
* Licence: Apache License 2.0 (LICENSE). The project's package metadata says MIT, but its
  LICENSE file is Apache-2.0.
* Kept unmodified in catalog_upstream/gpt-researcher.
* PyMuPDF 2.0 (Artifex Software, Inc.), pinned in its lockfile, is under the GNU Affero General
  Public License 3.0 (or Artifex's commercial licence, which Haskap does not use), as its wheel's
  own COPYING and metadata say; it holds MuPDF 1.28.5 (AGPL-3.0), and its layout and 4llm parts
  (their Python code and small ONNX models). The lockfile also pins pymupdf4llm 2.0 and
  pymupdf-layout 2.0, which are empty packages (metadata only: no code and no licence file)
  that make pip install PyMuPDF 2.0, where that code now is. Installed unchanged from PyPI by
  hash. Its corresponding source is pinned by sha256 and mirrored with the pin
  (scripts/build_mirror.py, REGISTRY_SOURCES): PyMuPDF 2.0's source distribution, MuPDF
  1.28.5's source archive, and its Linux x86-64 wheel, which alone holds the layout and 4llm
  Python source (its source distribution does not); also at
  https://pypi.org/project/PyMuPDF/2.0/ and
  https://mupdf.com/downloads/archive/mupdf-1.28.5-source.tar.gz.

**PaperQA (paper-qa, paper-qa-pypdf)**

* Source: https://github.com/Future-House/paper-qa, commit
  57e89f7223b0960d5ee5ea048c69e3c47e088572 (v2026.08.12).
* Copyright FutureHouse.
* Licence: Apache License 2.0 (LICENSE).
* Kept unmodified in catalog_upstream/paper-qa, and installed from the project's release wheels of that
  commit.

**BambooAI**

* Source: https://github.com/pgalko/BambooAI, commit
  2153bf8bf86d73afc264468aa2e7a329b60f0a70 (v2.7.4).
* Copyright (c) 2023-2026 Palo Galko. Licence: MIT (LICENSE).
* Kept unmodified in catalog_upstream/bambooai (its library, analyst and kernel; its web app and
  deployment files are not imported).
* Run on the 81 wheels `adapters/bambooai_adapter/requirements.lock` pins, installed from PyPI by
  hash and not redistributed, each under its own licence: among them pandas, numpy, scipy,
  scikit-learn, statsmodels, seaborn and IPython (BSD-3-Clause), matplotlib (its PSF-style
  licence), Plotly 5.24.1 (MIT), kaleido 0.2.1 (MIT, bundling a Chromium build under its BSD
  and third-party licences), pyarrow (Apache-2.0), openai (Apache-2.0), tiktoken (MIT), and for
  its Anthropic client anthropic 2.8.0 (MIT), docstring-parser 0.18.0 (MIT) and
  opentelemetry-api 1.45.2 (Apache-2.0).

**crewAI 1.15.45 (crewai, crewai-core, crewai-cli, crewai-tools)**

* Source: https://github.com/crewAIInc/crewAI, commit
  29311aeb08c5ec0079d95d1fad05f3b227518f52 (1.15.45).
* Copyright (c) 2025 crewAI, Inc. Licence: MIT (LICENSE).
* Kept unmodified in catalog_upstream/crewai (its four packages' sources, licence, README,
  pyproject files and uv.lock; its tests, docs and other packages are not imported), and
  installed from the project's own release wheels of that commit, which are that source byte for
  byte.
* Run on the 124 wheels `adapters/crewai_adapter/requirements.lock` pins (its own uv.lock's
  versions), installed from PyPI by hash and not redistributed, each under its own licence (all
  open source): among them lancedb, pyarrow, qdrant-client, openai, tokenizers, requests and
  tenacity (Apache-2.0), pydantic, instructor, mcp, rich, tiktoken and pdfplumber (MIT), numpy,
  lxml and click (BSD), certifi (MPL-2.0) and pytube (Unlicense).
* PyMuPDF 1.26.7 (https://github.com/pymupdf/PyMuPDF, Artifex Software, Inc.), which
  crewai-tools' PDF readers use, is under the GNU Affero General Public License 3.0 (or
  Artifex's commercial licence, which Haskap does not use), with the MuPDF it is built from
  (MuPDF 1.26.12, AGPL-3.0). AGPL is a free licence (strong copyleft): it is installed unchanged
  from PyPI by hash, and its corresponding source, PyMuPDF 1.26.7's source distribution and
  MuPDF 1.26.12's source archive, is pinned by sha256 and mirrored with crewAI's pin
  (scripts/build_mirror.py, REGISTRY_SOURCES), and available at its own addresses:
  https://pypi.org/project/PyMuPDF/1.26.7/ and
  https://mupdf.com/downloads/archive/mupdf-1.26.12-source.tar.gz.
* Its embedder: potion-base-8M by Minish Lab (https://huggingface.co/minishlab/potion-base-8M,
  revision bf8b056651a2c21b8d2565580b8569da283cab23), MIT, a model distilled from BAAI's
  bge-base-en-v1.5 (MIT); its two files downloaded by sha256 at install, not redistributed.

**browser-use 1.0.5**

* Source: https://github.com/browser-use/browser-use, commit
  e717df1839a2d7368b108de6694f01e9c659b0de (1.0.5).
* Copyright (c) 2024 Gregor Zunic. Licence: MIT (LICENSE).
* Kept unmodified in catalog_upstream/browser-use (its library, licence, README, MIGRATING.md and
  pyproject.toml; its examples, tests, static images and Docker files are not imported).
* Run on the 59 wheels `adapters/browser_use_adapter/requirements.lock` pins, installed from
  PyPI by hash and not redistributed, each under its own licence (all open source): its
  browser-harness 0.1.13, cdp-use 1.4.5, fetch-use 0.4.0, genai-prices 0.2.1, pydantic-ai-slim
  and pydantic-graph 2.66.0, pydantic, mcp and mcp-types 2.3.0, jiter, anyio, attrs, uuid7,
  pyjwt, jsonschema, referencing, rpds-py, typing-inspection, truststore, urllib3,
  charset-normalizer, docstring-parser, annotated-types, logfire-api and tiktoken (MIT);
  anthropic, openai, google-genai, google-auth, opentelemetry-api, requests, tenacity,
  python-multipart and distro (Apache-2.0); websockets 15.0.1, httpx, httpcore, httpx2,
  httpcore2, idna, click, pycparser, python-dotenv, starlette, sse-starlette and uvicorn
  (BSD-3-Clause); pyasn1 and pyasn1-modules (BSD-2-Clause); cryptography (Apache-2.0 OR
  BSD-3-Clause); certifi (MPL-2.0); cffi (MIT-0); pillow (MIT-CMU); griffelib (ISC); regex
  (Apache-2.0 AND CNRI-Python); sniffio (MIT OR Apache-2.0); typing-extensions (PSF-2.0);
  h11 (MIT).
* Its browser is the browser relay's pinned Chrome for Testing 156.0.8078.80 (see Chrome for
  Testing above), downloaded at install and not redistributed.
* Its telemetry (PostHog, also browser-harness's) and update check are off by its own settings
  (`ANONYMIZED_TELEMETRY=false`, `BROWSER_USE_NO_UPDATE_CHECK=1`); its jail has no network
  but Haskap's proxy and browser relay either way.

## The LangGraph host

* **LangGraph** 1.2.24. Copyright (c) 2024 LangChain, Inc. MIT License; the full text is in
  `system_upstream/langgraph/LICENSE`. Source: https://github.com/langchain-ai/langgraph at
  58a6e1cc5b7dfc3619fc6e7e7573b040d554649b (the 1.2.24 tag), kept unmodified in
  `system_upstream/langgraph/` (the repository keeps its record); installed from PyPI by hash
  through `requirements.lock` (langgraph 1.2.24, langgraph-checkpoint 4.3.2,
  langgraph-prebuilt 1.1.3, langgraph-sdk 0.4.10), not redistributed.
* LangGraph, langgraph-checkpoint, langgraph-prebuilt, langgraph-sdk, langchain-core,
  langchain-protocol and langsmith: MIT.
* pyagentspec (Open Agent Spec): Apache-2.0 OR UPL-1.0.
* ormsgpack: Apache-2.0 OR MIT.
* httpx2, httpcore2, xxhash, uuid-utils, jsonpatch, jsonpointer, zstandard and
  requests-toolbelt: BSD or Apache-2.0.
  * **zstandard** 0.25.0 (python-zstandard, BSD-3-Clause) also decompresses the zstd-
    compressed layers of a catalog entry's pinned OCI image (`harness.runtime.container`),
    so no entry's image needs the system's `zstd`. It is installed from Haskap's own
    hash-locked `requirements.lock`, pinned by sha256 like every other dependency.
* truststore: MIT.

LangSmith tracing is never turned on.

## Catalog entries: software checks

* **gitleaks** 8.30.1. Copyright (c) 2019 Zachary Rice. MIT. The release binary is
  downloaded from github.com/gitleaks/gitleaks at install, not redistributed; its source is in
  catalog_upstream/gitleaks (commit 83d9cd684c87d95d656c1458ef04895a7f1cbd8e).
* **opengrep** 1.33.1. Copyright (C) 2019-2024 Semgrep Inc. and the opengrep contributors.
  LGPL-2.1-only. Run unmodified from its signed release binary, not redistributed. The
  corresponding source is at github.com/opengrep/opengrep, commit
  092c80faa0817840228349f93eff12a50fb9cf6b (also in catalog_upstream/opengrep).
* **OSV-Scanner** 2.7.0. Google LLC. Apache-2.0. Its source is in catalog_upstream/osv-scanner
  (github.com/google/osv-scanner, commit bfe2f84abd2f09fe0b83ba7f6dad40d296762f40). It queries
  osv.dev at run time; no vulnerability data is pinned or redistributed.
* **Syft** 1.57.2. Copyright (c) Anchore, Inc. Apache-2.0. The release binary is downloaded
  from github.com/anchore/syft at install, not redistributed; its source is in
  catalog_upstream/syft (commit 1a72047fd46c72e0a12ee77e24b23d2316753d08, the v1.57.2 tag).
* **Trivy** 0.76.2. Copyright (c) Aqua Security Software Ltd. and the Trivy contributors.
  Apache-2.0. The release binary is downloaded from github.com/aquasecurity/trivy at install,
  not redistributed; its source is in catalog_upstream/trivy (commit
  3f6334d223b52188324af3b9923b4249cd206652, the v0.76.2 tag, a release after its March 2026
  supply-chain compromise).
* **Pandoc** 3.14. Copyright (C) 2006-2024 John MacFarlane. GPL-2.0-or-later, run unmodified
  as a separate program. The release binary is downloaded from github.com/jgm/pandoc at
  install, not redistributed; the corresponding source is in catalog_upstream/pandoc (commit
  3dde36a9ddd68b8677397d9c59c891d9b8763b89, the 3.14 tag).
* **lychee** 0.24.2. Copyright (c) 2022 The lychee maintainers. Apache-2.0 OR MIT. Its source
  is in catalog_upstream/lychee (github.com/lycheeverse/lychee, commit
  2bba271688c1abb1503097a064e6c3bc1d1b6a9b, the lychee-v0.24.2 tag).
* **ruff** 0.17.6. Copyright (c) 2022 Charles Marsh. MIT. Run unmodified from its release
  binary, downloaded from github.com/astral-sh/ruff at install, not redistributed; its source is
  in catalog_upstream/ruff (commit a7ba68b4919e56b6af949a42b2da38fe4eec67a9, the 0.17.6 tag).
* **ShellCheck** 0.11.0. Copyright 2012-2022 Vidar Holen and contributors. GPL-3.0-or-later
  (copyleft). Run unmodified from its release binary, downloaded from
  github.com/koalaman/shellcheck at install, not redistributed or linked into Haskap. The
  corresponding source is at that address, commit aac0823e6b58f8a499e856e93738082691cbf212,
  the v0.11.0 tag (also in catalog_upstream/shellcheck).
* **typos** 1.52.2. Copyright (c) Individual contributors. MIT OR Apache-2.0. Run unmodified
  from its release binary, downloaded from github.com/crate-ci/typos at install, not
  redistributed; its source is in catalog_upstream/typos (commit
  276087d9a4f06398b3e04825487805e2d7375888, the v1.52.2 tag).
* **axe-core** 4.14.0. Copyright (c) Deque Systems, Inc. MPL-2.0, run unmodified from its npm
  release (the corresponding source is at github.com/dequelabs/axe-core, commit
  e797173108eadfa4355fe06af331791734e1757f, also in catalog_upstream/axe-core), with puppeteer-core
  25.17.0 (Apache-2.0) and the packages `adapters/axe_core_adapter/package-lock.json` pins.
  Installed from the npm registry, not redistributed.
* **Lighthouse CI** 0.16.1 (@lhci/cli) with **Lighthouse** 13.6.0. Copyright Google LLC.
  Apache-2.0, run unmodified from their npm releases with the 342 packages
  `adapters/lighthouse_ci_adapter/package-lock.json` pins. Installed from the npm registry,
  not redistributed. Nothing is uploaded (`lhci upload` is never run). Lighthouse CI's source
  is in catalog_upstream/lighthouse-ci (github.com/GoogleChrome/lighthouse-ci, commit
  b0c42f47e6abef0801e90e7ef54e2b22c4c1443f).
* Both draw in **Chrome Headless Shell** 156.0.8078.4 and run on **Node** 24.21.0, the same
  pinned builds as the mermaid-cli entry's (see that entry).
* **adapters/opengrep_adapter/rules/haskap-security.yaml** is Haskap's own (Apache-2.0). No
  Semgrep or opengrep community rules are included.
* **Bandit** 1.9.4. PyCQA and the Bandit contributors. Apache-2.0, run unmodified from its
  source in catalog_upstream/bandit (commit 92ae8b82fb422a639f0ed8d99e96cea769594e08), with the 12
  wheels `adapters/bandit_adapter/requirements.lock` pins (its sarif extra's sarif-om and
  jschema-to-python, MIT; stevedore, pbr and PyYAML; rich; all MIT, BSD or Apache-2.0).
* **markdownlint-cli2** 0.24.1 with **markdownlint-cli2-formatter-sarif** 0.0.5. Copyright
  David Anson. MIT, run unmodified from their npm releases (source in
  catalog_upstream/markdownlint-cli2, commit c01a1853c19b175aee6a09f24e2ad9b748c485ad) with the 89
  packages `adapters/markdownlint_cli2_adapter/package-lock.json` pins (markdownlint and
  markdown-it MIT; the rest MIT, ISC, BSD-2-Clause, BSD-3-Clause, and argparse PSF-2.0).
  Installed from the npm registry, not redistributed. It runs on the same pinned Node.
* **Vale** 3.27.0. Copyright Joseph Kato and the Vale contributors. MIT. Its project's own
  release builds, downloaded at install and checked by sha256, not redistributed; its source
  is in catalog_upstream/vale (commit 4ce91ef208b37f9ac2894766e8cd7b33ffe3baed). The 57 Go modules
  its build links (read from the binary's build record) are MIT, BSD-2-Clause, BSD-3-Clause
  or Apache-2.0. Its **Microsoft style** (vale-cli/Microsoft v0.15.2, commit 6ea641c1,
  Copyright (c) 2018-2019 Joseph Kato, MIT) is downloaded from its release at install, with
  its licence, as are its **Google** (v0.7.2, MIT), **write-good** (v0.4.1, MIT),
  **proselint** (v0.3.4, BSD-3-Clause), **Readability** (v0.2.0, MIT) and **alex** (v0.2.3,
  MIT) styles (vale-cli, Joseph Kato), each with its licence file from the same commit.
* **GuardDog** 3.2.0. Copyright Datadog, Inc. Apache-2.0; its NOTICE and third-party list are
  kept in catalog_upstream/guarddog (commit 3da172679cb58b1c9a780f9f5d640f855be016dc), from which it
  runs unmodified. Its YARA rules are its own. Its 33 locked wheels are open source; among
  them pygit2 (GPL-2.0 with the linking exception; its wheel bundles libgit2, under the same
  licence, libssh2, BSD-3-Clause, and OpenSSL, Apache-2.0), yara-python (Apache-2.0; it
  bundles YARA, BSD-3-Clause, and OpenSSL 1.1's libcrypto, under the OpenSSL licence),
  nono-py (Apache-2.0), boto3 (Apache-2.0) and certifi (MPL-2.0). Installed from PyPI
  unchanged, not redistributed. The packages it checks are downloaded from their registries
  at run time into the run's scratch, read and never run, and deleted with it.
* **mutmut** 3.8.1. Copyright Anders Hovmöller and the mutmut contributors. BSD-3-Clause, run
  unmodified from its source in catalog_upstream/mutmut (commit
  41353df71526c8309e77521b9342a539dd434479), with the 18 wheels
  `adapters/mutmut_adapter/requirements.lock` pins (pytest, coverage Apache-2.0, libcst,
  textual and the rest MIT, BSD or Apache-2.0).
* **Pynguin** 0.48.0. Copyright the Pynguin contributors. MIT (its docs' files CC-BY-4.0, a
  few source files Apache-2.0 or BSD-2-Clause, as their SPDX lines say; the texts are in
  catalog_upstream/pynguin/LICENSES), run unmodified from its source in catalog_upstream/pynguin (commit
  a5c25284a432dd915c36088979b5efd9114fa92d), with the 46 wheels
  `adapters/pynguin_adapter/requirements.lock` pins, its openai extra among them (openai
  Apache-2.0; pathspec, certifi and tqdm MPL-2.0, tqdm also MIT; the rest MIT, BSD or
  Apache-2.0).
* **Codex Security** npm-v0.8.3 (https://github.com/openai/codex-security, commit
  e5d5f2c7d4986c5aeb3bb773dfbd334dfee47d2d). Copyright 2025 OpenAI. Apache-2.0 (LICENSE); the
  project ships no NOTICE file. Its LICENSE, README, SECURITY.md and TypeScript SDK
  (`sdk/typescript`) are kept unmodified in catalog_upstream/codex-security. Run unmodified from
  its npm release (@openai/codex-security 0.8.3) with the 126 packages
  `adapters/codex_security_adapter/package-lock.json` pins (MIT, Apache-2.0, ISC and
  BSD-3-Clause; type-fest MIT OR CC0-1.0), on Node 24.21.0 (MIT). Installed from the npm
  registry with install scripts off, not redistributed.
* **Strix** v1.7.1 (https://github.com/usestrix/strix, commit
  685bbc8138d35fc9fe378ac37ec0d9198b9c46a3). Copyright 2025 OmniSecure Inc. Apache-2.0
  (LICENSE); the project ships no NOTICE file. Kept unmodified in catalog_upstream/strix and run
  from there, on the 89 wheels `adapters/strix_adapter/requirements.lock` pins (among them the
  OpenAI Agents SDK 0.19.4, openai 2.54.0, LiteLLM 1.109.1, docker 7.2.0 and Caido's
  caido-sdk-client 0.3.2), installed from PyPI by hash, not redistributed, each under its own
  licence. The containers it starts run Strix's own image, `ghcr.io/usestrix/strix-sandbox`
  1.4.1, pulled by its digest
  (sha256:69755eba2748fef0e998077018b71733a1f75fb2690bb6662c8a23612ac4f74a) and never changed:
  a Kali Linux base with nmap, nuclei, opengrep, sqlmap and other tools, each under its own
  licence; not redistributed by Haskap. Its telemetry is off.
* **OWASP ZAP** 2.17.0 (https://github.com/zaproxy/zaproxy, commit
  8a1bff313f4d183dba5aa154ecbe89ad751c9153, the v2.17.0 tag). Copyright © 2010-2024 ZAP
  Development Team (its LEGALNOTICE.md). Apache-2.0 (LICENSE). Its LICENSE, LEGALNOTICE.md and
  README are kept unmodified in catalog_upstream/zaproxy; LEGALNOTICE.md lists the third-party
  libraries ZAP carries and their licences, and says ZAP is a fork of Paros Proxy 3.2.13
  (Clarified Artistic License). Run unmodified as ZAP's own image, `ghcr.io/zaproxy/zaproxy`
  2.17.0, pulled by its digest
  (sha256:9624669db72f54d86c4b46a7064518bd9bf79d8c61a4c31befa9923489f328af) and never changed,
  with its Java runtime and add-ons; not redistributed by Haskap. The adapter's shim runs on the
  6 wheels `adapters/zaproxy_adapter/requirements.lock` pins (docker 7.1.0 and requests,
  Apache-2.0; urllib3 and charset-normalizer, MIT; idna, BSD-3-Clause; certifi, MPL-2.0).
* **REA (Reverse Engineer Anything)** rea-agents 6.9.0 (https://github.com/morluto/rea, commit
  d74549e495c58eb4a560279fd9f05508401ea0a0). Copyright (c) 2026 morluto. MIT (LICENSE). Kept
  unmodified in catalog_upstream/rea (its source, scripts, patches and package files, with its
  DISCLAIMER.md, its own THIRD_PARTY_NOTICES.md and the licence texts in its `licenses/`
  folder), and built at install by its own `npm run compile` from the 966 packages
  `adapters/rea_adapter/package-lock.json` pins, installed from the npm registry, not
  redistributed: mostly MIT, ISC, Apache-2.0, BSD and BlueOak-1.0.0, with Lightning CSS
  (MPL-2.0), frida 17.23.2 (LGPL-2.0 WITH WxWindows-exception-3.1), openpgp 6.3.2
  (LGPL-3.0-or-later), caniuse-lite (CC-BY-4.0) and argparse (Python-2.0). It runs on Node
  22.23.4 (MIT), downloaded from nodejs.org by sha256. The analysis tools it can call (Ghidra,
  IDA, JADX, Binwalk, TShark and others) are the person's own installations; Haskap installs
  none of them.
* **Claude-BugHunter** v2.1.0 (https://github.com/elementalsouls/Claude-BugHunter, commit
  6a2153d9932adf41fa4d7f5dee626047c5005a83). Copyright (c) 2026 Sachin Sharma. MIT for its
  code (LICENSE) and CC BY 4.0 for its skill content (LICENSE-CONTENT); its NOTICE file is
  kept. Kept unmodified in catalog_upstream/claude-bughunter (its 84 skills, commands, the cbh
  CLI, engine, MCP, docs and licence files), offered to a host agent as a skill pack; Haskap
  installs nothing of it and runs its skills through the host.
* **CodeQL** v2.27.5 (GitHub, Inc.). **Non-free, not part of Haskap.** GitHub's CodeQL Terms and
  Conditions (LicenseRef-GitHub-CodeQL-Terms): use on open-source code, for academic research or
  a demonstration, unless the person has a GitHub Advanced Security licence. Its record,
  `nonfree_upstream/codeql`, keeps GitHub's github/codeql-cli-binaries repository at commit
  7274f981f30c144fac3cd32bfb0ac70e1add9925 (the v2.27.5 tag): its LICENSE.md (the terms, word
  for word), README, changelog and issue settings, no program. The CLI and its standard query
  packs are GitHub's own CodeQL bundle (github/codeql-action's codeql-bundle-v2.27.5 release),
  downloaded from GitHub at install by the sha256 GitHub records, never carried. The terms name
  no copyright line; GitHub, Inc. is the party they name.
* **Burp Suite** desktop 2026.11.2 (PortSwigger Ltd). **Non-free, not part of Haskap.**
  PortSwigger's terms (LicenseRef-PortSwigger-Burp-Terms): Community free, Professional on the
  person's own paid licence. Its record, `nonfree_upstream/burp-suite`, keeps PortSwigger's
  burp-extensions-montoya-api repository at commit daccdcaafb47025eb9c6c6d61f7700e95059a719,
  its LICENSE (the Burp Suite Professional Licence Agreement, word for word) and README only.
  The JAR is downloaded from portswigger.net at install by the sha256 PortSwigger publishes,
  never carried, and runs on Eclipse Temurin JDK 25.0.5.1 (GPL-2.0 with the Classpath
  exception), downloaded from Adoptium's GitHub release by sha256. The skill it gives is Trail
  of Bits Skills' burpsuite-project-parser (CC-BY-SA-4.0, see that pack), read from that pack's
  pinned source.

## Catalog entries: skill packs

Each pack is kept unmodified in catalog_upstream/<id>, in full or in part as its record lists.

* Marketing Skills (coreyhaines31/marketingskills, commit
  1f837447b20bb6f0e72d87b80ece1c221c362c7d): MIT, Copyright (c) 2025 Corey Haines. Its
  collector runs on Node.js 24.21.0 (MIT), downloaded unmodified from nodejs.org at install.
* scientific-agent-skills, for the scientific-skills entry (Scientific Skills)
  (K-Dense-AI/scientific-agent-skills, commit 2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5; in
  part in catalog_upstream/scientific-skills: 174 of its 177 skills and the licence, 155 offered):
  MIT, Copyright (c) 2025 K-Dense Inc.; most skills name a licence in their front matter,
  often that of the tool they describe (MIT, Apache-2.0, BSD, GPL, CC-BY-4.0 and others), and
  primekg, glycoengineering and phylogenetics say "Unknown". The three skills whose licences
  are not free are left out of the import, so they are never downloaded with this entry:
  what-if-oracle (CC BY-NC-SA 4.0), deepspot-m (PolyForm-Noncommercial-1.0.0) and rowan
  ("Proprietary (API key required)"), each offered only as its own entry, below (What-If
  Oracle, DeepSpot-M and Rowan). Its scientific Python environment's 451 wheels are pinned by
  hash in `adapters/scientific_skills_adapter/requirements.lock`, each under its own
  open-source licence (BSD, MIT, Apache-2.0, LGPL, GPL, MPL, CeCILL, ZPL and the PSF's; PyMuPDF
  2.0 AGPL-3.0, with its built-in layout and 4llm parts and their small models, pymupdf4llm 2.0
  and pymupdf-layout 2.0 being empty packages that only require it; RDKit BSD-3-Clause;
  PyTorch BSD-3-Clause as the CPU-only build); none ships with Haskap. PyMuPDF 2.0's
  corresponding source is mirrored with the pin, as for GPT Researcher (above). The
  skills that need an older Python have environments of their own on python-build-standalone's
  CPython 3.11.18 and 3.10.22 (PSF License; `config/toolchains.yaml` entry_python_3_11 and
  entry_python_3_10), downloaded by sha256 when it is installed.
* awesome-gamedev-agent-skills (gamedev-skills/awesome-gamedev-agent-skills, commit
  c6ca6c41c839b68319ffc08430b99ab768debc32): Apache-2.0, Copyright 2026 Abhishek Barali and
  contributors. Its NOTICE is kept in `catalog_upstream/gamedev-skills/NOTICE`.
* premortem-skill (PabloNAX/premortem-skill, commit c43a3945eff7b3c5c511607b5cbb97fd56aa93e2):
  MIT, Copyright (c) 2026 premortem-skill contributors.
* frontend-slides (zarazhangrui/frontend-slides, commit
  9906a34d640d2111f724544cbc50f7f130569ae1): MIT, Copyright (c) 2025 Zara Zhang.
* superpowers (obra/superpowers, commit 22f0b463e7a5e579904dd6211a520321035526f7): MIT,
  Copyright (c) 2025 Jesse Vincent.
* academic-research-skills v3.24.3 (Imbad0202/academic-research-skills, commit
  36b22af2ff7b463e5f616f1d616a8f0cb7f43c35): CC BY-NC 4.0 (Attribution-NonCommercial 4.0
  International), Copyright (c) 2026 Cheng-I Wu. **Non-free, not part of Haskap**: carried
  unmodified in `nonfree_upstream/academic-research-skills/` with its LICENSE word for word,
  as its licence allows; free for non-commercial use only, and Haskap asks before a plan uses
  it.
* claude-scientific-writer v2.9.1 (K-Dense-AI/claude-scientific-writer, commit
  a2cbb1cc004014493dfe3dcd043f8f3a18134f86; part: 19 skill folders and the licence, 18
  offered): MIT, Copyright (c) 2025 K-Dense Inc.;
  its markitdown skill's LICENSE.txt is Microsoft's MIT. Its scripts' Python wheels are pinned
  by hash in `adapters/scientific_writer_adapter/requirements.lock` (markitdown MIT, magika
  Apache-2.0 with its small built-in file-type model, lifelines MIT, autograd-gamma MIT,
  python-pptx MIT, pdf2image MIT, and the rest BSD, MIT or Apache-2.0).
* **TinyTeX** v2026.11 (rstudio/tinytex-releases; TeX Live 2026 under its free licences,
  mostly LPPL, GPL and public domain), and from TeX Live 2025's frozen archive tikzposter,
  beamerposter, a0poster, type1cm, pgfplots, qrcode, sfmath and xurl (LPPL or GPL), for
  Scientific Writer and Scientific Skills; downloaded unmodified at install.
* **poppler-utils** 26.01 (GPL-2.0-or-later), Ubuntu's package, for their slide pictures.
* knowledge-work-plugins (anthropics/knowledge-work-plugins; part: its legal, finance and data
  plugins): Apache-2.0, Anthropic, PBC (the manifests' authors; its LICENSE is the Apache
  License 2.0 text with no copyright line of the project's, followed by a few lines of
  unrelated text, kept as they are).
  * legal and finance, commit e91a1345: kept unmodified in catalog_upstream/knowledge-work-legal
    and catalog_upstream/knowledge-work-finance; their connector settings are kept and never
    used. Not listed in the catalog.
  * data, for the knowledge-work-data entry (Knowledge Work Data), commit
    0e0fcacddcc892eb92a1b7873ff9d68159c47571: its data plugin (all 10 skills, README,
    CONNECTORS.md and .mcp.json, with the plugin's own LICENSE, the Apache License 2.0 text) and
    the repository's LICENSE, kept unmodified in catalog_upstream/knowledge-work-data. Its
    connectors (remote MCP servers of Snowflake, Databricks, BigQuery, Hex, Amplitude,
    Atlassian and Definite) are kept and never used. The Python its skills write runs on the 26
    wheels `adapters/knowledge_work_data_adapter/requirements.lock` pins (pandas, numpy, scipy,
    statsmodels, matplotlib, seaborn, plotly, DuckDB, openpyxl, pyarrow and their
    dependencies), installed from PyPI by hash, not redistributed, each under its own licence.
* pm-claude-skills v84.0.0 (mohitagw15856/pm-claude-skills, commit
  e0009a385c480fb0b5687e7412df67c7c64f7cee; part: red-team-review and assumption-audit, for
  Plan Critique, plan-critique; explain-simply, for Explain Simply): MIT, Copyright (c) 2026
  Mohit Aggarwal.
* ui-ux-pro-max-skill v2.15.0 (nextlevelbuilder/ui-ux-pro-max-skill, commit
  a38d04c3d5c298c851dbe5e6ee1965ee3de42cb5; part: its `.claude/skills` folder with all 7 skills
  offered, its LICENSE and README): MIT, Copyright (c) 2024 Next Level Builder. Its
  ui-ux-pro-max search tool uses Python's standard library only; its other skills' scripts run
  on Node 24.21.0 (MIT, from nodejs.org by sha256) and on the 27 wheels
  `adapters/ui_ux_pro_max_adapter/requirements.lock` pins (from PyPI by hash, each under its own
  licence), neither redistributed.
* impeccable skill-v4.10.0 (part: its impeccable skill, LICENSE and NOTICE.md), commit
  b49177d3: Apache-2.0, Copyright 2025 Paul Bakaus. Its NOTICE is kept in
  `catalog_upstream/impeccable/NOTICE.md`; its iOS and Android references are distilled from
  ehmo's platform-design-skills (MIT). Its engine binary (engine-v0.1.27, Apache-2.0, the
  project's own build), which its launcher would download from the project's releases, is
  downloaded by Haskap's installer instead, checked against the sha256 the skill records, and
  run unmodified; it is not carried in this repository.
* **Anthropic Skills** (https://github.com/anthropics/skills, commit
  e4bb5d960d87126ff3b3a8af1a104b7db67560ba; part: the 18 skill folders that carry their own
  LICENSE.txt, all offered; doc-coauthoring, which carries none, is not imported; the
  repository has no licence at its root). Apache-2.0, each skill's LICENSE.txt: "Copyright
  2026 Anthropic, PBC." in 13 of them; docx, pdf, pptx and xlsx keep the licence's template
  line ("Copyright [yyyy] [name of copyright owner]") and frontend-design has none. Kept
  unmodified in catalog_upstream/anthropic-skills. What its skills run is downloaded at install,
  each by its project's published sha256, and not redistributed: LibreOffice 26.8.2 (The
  Document Foundation's Linux build, MPL-2.0); pandoc 3.13 (its static build,
  GPL-2.0-or-later); qpdf 12.3.2 (Apache-2.0), poppler-utils 26.01 (GPL-2.0-or-later) and
  Tesseract 5.5.0 (Apache-2.0), Ubuntu 26.04's packages, with tessdata_fast's English and
  orientation data (Apache-2.0, the same commit as OCRmyPDF's); Node 24.21.0 (MIT) with the 77
  packages `adapters/anthropic_skills_adapter/package-lock.json` pins (docx, pptxgenjs, React,
  sharp, pdf-lib, pdfjs-dist and jszip among them; mostly MIT, Apache-2.0 and ISC, with sharp's
  libvips builds under LGPL-3.0-or-later, as separate shared libraries); pnpm 10.34.7 (MIT);
  the 72 wheels `adapters/anthropic_skills_adapter/requirements.lock` pins (from PyPI by hash,
  each under its own licence); and Playwright's Chrome Headless Shell 156.0.8078.4 (see
  Chrome Headless Shell below).
* **Cloud and DevOps Skills** (devops-skills; https://github.com/wshobson/agents, commit
  42203085cfc5736204bf0f6d436dff7e1da0bf3f; kept whole: every plugin and the licence; 185
  skills offered): MIT, Copyright (c) 2024 Seth Hobson. Kept unmodified in
  catalog_upstream/devops-skills. It installs nothing.
* **Modern Web Guidance** (modern-web-guidance; https://github.com/GoogleChrome/modern-web-guidance,
  commit 2b4aa13a72dd47cd135b06ce5abfccd92e19b24f; part: its `skills/` folder, with the
  modern-web-guidance and chrome-extensions skills both offered, and its LICENSE): Apache-2.0,
  Copyright Google LLC / the Chrome team. Kept unmodified in
  catalog_upstream/modern-web-guidance. Its ~211 web-platform guides are **CC-BY-4.0**
  (Creative Commons Attribution 4.0), text derived from MDN, W3C, WHATWG and IETF material, as
  the project states. Its search CLI and the prebuilt static embedding index the git
  repository does not track are pinned to the project's own npm package (npm 1.0.2,
  skill-version 2026_11_16-268fb9ea): modern-web-guidance-1.0.2.tgz from the npm registry (a
  permanent registry, listed and not redistributed), checked against its sha256; it is
  self-contained (no npm dependencies and no model download) and runs fully offline on the
  pinned Node 26.13.1 (MIT, from nodejs.org by sha256). The tarball bundles, webpacked into its
  CLI, @ts-morph/common, boolbase, css-select, css-what, cssom, cssomnom, dom-serializer,
  domelementtype, domhandler, domutils, entities, fdir, linkedom, nth-check, path-browserify,
  picomatch, tinyglobby, ts-morph and uhyphen (MIT, ISC and BSD-2-Clause; their notices are in
  the package's own THIRD_PARTY_NOTICES). Telemetry (Google Clearcut) is turned off
  (DISABLE_TELEMETRY=1). The `npx` wrapper that makes the skill's documented
  `npx -y modern-web-guidance@latest ...` resolve to the pinned CLI offline is Haskap's own
  (adapters/modern_web_guidance_adapter/shim/npx.mjs), not part of the upstream.
* **Humanizer** (https://github.com/blader/humanizer, commit
  a32f24407364c74c812b43c15926d638bee1e072; kept whole: one skill at its root): MIT, Copyright
  (c) 2025 Siqi Chen. Kept unmodified in catalog_upstream/humanizer. It installs nothing.
* **Matt Pocock Skills** v1.3.2 (matt-pocock-skills; https://github.com/mattpocock/skills, commit
  d1478fcb140db0b93c0c8df17bcfd311844749d0; kept whole, the 27 skills its plugin ships offered):
  MIT, Copyright (c) 2026 Matt Pocock. Its pr skill credits Dex Horthy (HumanLayer)'s show-me,
  as its front matter and CREDITS.md say. Kept unmodified in catalog_upstream/matt-pocock-skills.
  It installs nothing.
* **Agent Skills by Addy Osmani** 0.6.18 (agent-skills; https://github.com/addyosmani/agent-skills,
  commit e997ac5b9a74eab332d5e9793bb38a38c8cfdd74; kept whole, its 26 skills and 5 agents offered):
  MIT, Copyright (c) 2025 Addy Osmani. Kept unmodified in catalog_upstream/agent-skills. Node.js
  24.21.0 (MIT) is downloaded unmodified from nodejs.org at install.
* **Claude Code Game Studios** v1.3.0 (claude-code-game-studios;
  https://github.com/Donchitos/Claude-Code-Game-Studios, commit
  abc0de79d6ceb0b5d7aa693945849b3937afbe6a; kept whole, 73 of its 78 skills and its 49 agents
  offered): MIT, Copyright (c) 2026 Donchitos. Kept unmodified in
  catalog_upstream/claude-code-game-studios. Node.js 24.21.0 (MIT) is downloaded unmodified from
  nodejs.org, and Playwright's Chrome Headless Shell 156.0.8078.4 (see Chrome Headless Shell
  below) from its CDN, at install.
* **PM Skills** v2.3.0 (pm-skills; https://github.com/phuryn/pm-skills, commit
  9af7bfd0bc47fdad43c2eaa7a43cd13918e7aaef; kept whole: all 72 skills and the licence, 69
  offered): MIT, Copyright (c) 2026 Pawel Huryn. Kept unmodified in catalog_upstream/pm-skills.
  It installs nothing.
* **Trail of Bits Skills** (https://github.com/trailofbits/skills, commit
  149d7b21f4067765b82e67029730b42d228ef4b4; kept whole: every plugin and the licence; 97 skills
  offered): CC-BY-SA-4.0 (Creative Commons Attribution-ShareAlike 4.0 International, a free
  copyleft licence), Trail of Bits. Its LICENSE is the licence text and states no copyright line;
  Trail of Bits is the author its manifest names. Kept and run unmodified in
  catalog_upstream/trail-of-bits-skills. The tools its skills run are installed with it, each
  the project's own published build (or, on Linux, Ubuntu 26.04's package), checked by its
  pinned sha256 and not redistributed, all open source, as its manifest lists them: uv; Semgrep
  CE (LGPL-2.1), Slither (AGPL-3.0) with crytic-compile and solc-select, Trailmark and
  yara-python in its own Python; LLVM 23.1.5 (Apache-2.0 WITH LLVM-exception); Rust 1.99.1;
  Go 1.27.4; Temurin JDK 25 (GPL-2.0 with the Classpath exception) and Maven 3.9.16
  (Apache-2.0); the .NET 9 SDK (MIT); Node.js 24.21.0 (MIT); Ruby 3.4.5 (Ruby licence or
  BSD-2-Clause); Foundry 1.10.0 (MIT or Apache-2.0); Echidna 2.4.0 (AGPL-3.0); Lean 4.36.0
  (Apache-2.0); YARA-X 1.24.0 (BSD-3-Clause); GitHub CLI 2.105.0 (MIT); apktool 3.0.3
  (Apache-2.0); CMake 4.4.4 and Ninja 1.13.2; on Linux Valgrind 3.26.0 (GPL-2.0) and GNU Make
  4.4.1 (GPL-3.0); and on Linux AFL++ 5.03c (AGPL-3.0-or-later) and ProVerif 2.05 (GPL-2.0),
  built at install from their pinned sources, ProVerif with OCaml 5.5.2 (LGPL-2.1 with the
  OCaml linking exception) built on the pinned Zig 0.17.1 (MIT). Its container steps run on
  rootless Podman 6.1.4 as podman-static builds it (Podman Apache-2.0; crun, passt and
  fuse-overlayfs GPL-2.0-or-later; libfuse LGPL-2.1), the Docker CLI 29.10.0 (Apache-2.0,
  Docker's static build) and kind 0.33.0 (Apache-2.0), each pinned by sha256 in
  `config/toolchains.yaml` (podman, docker_cli, kind), Linux only. CodeQL and Burp Suite, which
  some of its skills name, are not part of it: they are their own entries, in the non-free
  area.
* **What-If Oracle** (what-if-oracle; the what-if-oracle skill of
  https://github.com/K-Dense-AI/scientific-agent-skills, commit
  2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5, by AHK Strategies (ashrafkahoush-ux), in K-Dense
  Inc.'s collection): CC BY-NC-SA 4.0 (Attribution-NonCommercial-ShareAlike 4.0 International),
  as its SKILL.md declares; the repository's own licence is MIT, Copyright (c) 2025 K-Dense Inc.
  **Non-free, not part of Haskap**: carried unmodified in `nonfree_upstream/what-if-oracle/`
  (the skill's folder and the repository's LICENSE.md, word for word), as its licence allows;
  free for non-commercial use only, changed copies keep the same licence, and Haskap asks
  before a plan uses it whether the work is non-commercial. Its SKILL.md names no copyright
  line. It installs nothing.
* **DeepSpot-M** (deepspot-m; the deepspot-m skill of
  https://github.com/K-Dense-AI/scientific-agent-skills, commit
  2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5, by the Ratschlab, ETH Zurich, in K-Dense Inc.'s
  collection): PolyForm Noncommercial 1.0.0, as its SKILL.md declares; the repository's own
  licence is MIT, Copyright (c) 2025 K-Dense Inc. **Non-free, not part of Haskap**: carried
  unmodified in `nonfree_upstream/deepspot-m/` (the skill's folder and the repository's
  LICENSE.md, word for word), as its licence allows; free for non-commercial use only, and
  Haskap asks before a plan uses it whether the work is non-commercial. It installs, from PyPI
  by hash and not redistributed (`adapters/deepspot_m_adapter/requirements.lock`): deepspotm
  1.0.0 (PolyForm Noncommercial 1.0.0, the Ratschlab), PyTorch 2.7.1 and torchvision 0.22.1 as
  their CPU-only builds (BSD-3-Clause), Transformers, PEFT and Accelerate (Apache-2.0), Lightning
  (Apache-2.0), timm (Apache-2.0), the Hugging Face Hub (Apache-2.0), AnnData (BSD-3-Clause) and
  their dependencies, each under its own open-source licence; and its tiling environment
  (`adapters/deepspot_m_adapter/envs/histolab.lock`, the same pins as Scientific Skills':
  histolab 0.7.0, Apache-2.0; OpenSlide from the openslide-bin wheel, LGPL-2.1; openslide-python
  1.3.1, LGPL-2.1, built from its source archive at install) on python-build-standalone's
  CPython 3.10.22. Its model's weights (https://huggingface.co/ratschlab/DeepSpotM, CC BY-NC-SA
  4.0, gated by its authors) are never installed, carried or mirrored by Haskap: its first run
  downloads them with the person's own approved Hugging Face token, at revision
  48be27af436a50e5c74175680ac2b7b2596a506b, and Haskap keeps that copy only on the person's
  computer, in the entry's own model cache (removed when it is uninstalled or cleared), for
  their later runs.
* **Rowan** (rowan; the rowan skill of https://github.com/K-Dense-AI/scientific-agent-skills,
  commit 2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5, by Rowan Scientific Corporation, in K-Dense
  Inc.'s collection): "Proprietary (API key required)", as its SKILL.md declares, used under
  Rowan's Terms of Service (https://labs.rowansci.com/terms-of-service, last updated September
  17, 2025) with the person's own Rowan account (LicenseRef-Rowan-Terms); the repository's own
  licence is MIT, Copyright (c) 2025 K-Dense Inc. **Non-free, not part of Haskap**, and **not
  carried**: neither its licence nor Rowan's terms grant a right to copy it, so Haskap keeps
  only its record (`nonfree_upstream/rowan/.haskap-upstream.json`, naming the skill's folder and
  the repository's LICENSE.md), Haskap's mirror never copies it, and each person's own install
  fetches it from K-Dense's repository at that commit, accepted only at the record's tree hash.
  Haskap asks before a plan uses it whether the person's Rowan plan covers the work. It
  installs, from PyPI by hash and not redistributed (`adapters/rowan_adapter/requirements.lock`):
  rowan-python 3.2.0 (MIT, Copyright (c) Rowan Scientific Corporation), stjames 0.0.279 (MIT),
  RDKit (BSD-3-Clause), pandas (BSD-3-Clause), FastAPI (MIT) and their dependencies, each under
  its own open-source licence. Its workflows run on Rowan's service, api.rowansci.com, with the
  person's API key and credits.

## Catalog entries: documents and diagrams

**Docling (docling-slim) v2.150.1**

* MIT, the Docling contributors (IBM Research). https://github.com/docling-project/docling,
  commit 5e600e8d37a11f70b62f795ea1e3ce3a4052e551 (the v2.150.1 tag). Run unmodified from
  `catalog_upstream/docling`.
* Its dependencies:
  * docling-core and docling-parse: MIT.
  * pypdfium2: Apache-2.0 or BSD-3-Clause; it bundles PDFium (BSD-3-Clause).
  * python-docx, python-pptx, openpyxl, beautifulsoup4, marko and pylatexenc: MIT.
  * lxml, pandas and numpy: BSD-3-Clause.
  * pillow: MIT-CMU.
  * hatchling (build only): MIT.
  * Its models' runtime: PyTorch 2.9.0 and torchvision 0.24.0 (BSD-3-Clause, the PyTorch
    project's CPU-only builds), docling-ibm-models (MIT), transformers, accelerate,
    huggingface_hub, tokenizers, safetensors and hf-xet (Apache-2.0), opencv-python-headless
    (Apache-2.0; its bundled FFmpeg LGPL-2.1), SciPy (BSD-3-Clause), Rtree (MIT), and the
    rest MIT, BSD or Apache-2.0, as `adapters/docling_adapter/requirements.lock` pins them.
* Its models, downloaded unmodified from Hugging Face at install, not redistributed:
  * docling-layout-heron (commit 8f39ad3c): Apache-2.0, IBM Research.
  * TableFormer, accurate and fast, from docling-models v2.3.0 (commit fc0f2d45):
    CDLA-Permissive-2.0, IBM Research.
* Its OCR: Tesseract 5.5.0 and Leptonica 1.86 (Ubuntu's packages) and the tessdata_fast
  language data, the same pins and licences as OCRmyPDF's below.

**PDFMathTranslate (pdf2zh) v1.9.11**

* AGPL-3.0-only, © Byaidu and contributors. https://github.com/PDFMathTranslate/PDFMathTranslate,
  commit 0f0618d3303d064d97e7adb77557b21236c6cee0 (the v1.9.11 tag). Run unmodified as a
  separate program; its complete source is in `catalog_upstream/pdf-math-translate`.
* Dependencies, from PyPI wheels pinned by hash:
  * BabelDOC 0.2.33: AGPL-3.0 (funstory-ai).
  * PyMuPDF 1.25.2: AGPL-3.0 (Artifex).
* Data:
  * the DocLayout-YOLO-DocStructBench ONNX export: Apache-2.0 per its model card. It is
    derived from DocLayout-YOLO (opendatalab), which is AGPL-3.0.
  * Go Noto Kurrent: Unlicense.
  * Source Han Serif CN/TW/JP/KR: SIL OFL-1.1, from
    huggingface.co/datasets/awwaawwa/BabelDOC-Assets.

**D2 v0.9.0**

* MPL-2.0, Terrastruct, Inc. and the D2 contributors. https://github.com/d2lang/d2, commit
  d5a51743b6d5c00f1ec6f8340003f5d5a6ba4eda.
* Its project's own release builds are run unmodified, and its program source is in
  `catalog_upstream/d2`.
* Its bundled fonts and libraries are listed in its own THIRD_PARTY_NOTICES.txt (kept in
  `catalog_upstream/d2`). They include Source Sans Pro and Source Code Pro (SIL OFL-1.1), dagre (MIT)
  and ELK (EPL-2.0).

**Mermaid CLI 12.2.0**

* MIT, Tyler Long, Mindaugas Laganeckas, Alois Klink and the Mermaid CLI contributors.
  https://github.com/mermaid-js/mermaid-cli, commit
  a5372aa93ff4effdc7fe9d91c3371f980c15346e. Its source is fetched into `catalog_upstream/mermaid-cli`.
* Run unmodified from the npm registry with its dependency tree
  (`adapters/mermaid_cli_adapter/package-lock.json`), including Mermaid 12.3.0 (MIT),
  Puppeteer 25.17.0 (Apache-2.0), KaTeX (MIT), DOMPurify (MPL-2.0 OR Apache-2.0), ELK.js
  (EPL-2.0), Font Awesome Free (CC-BY-4.0, OFL-1.1, MIT), Open Sans and Recursive fonts
  (OFL-1.1). Each package's licence is in its own folder of the installation.
* It draws in Chrome Headless Shell 156.0.8078.4 and runs on Node 24.21.0, the same pinned
  builds as Playwright Test (see there).

**Graphviz 16.1.1**

* EPL-2.0, AT&T Research Labs and the Graphviz contributors.
  https://gitlab.com/graphviz/graphviz, commit b2a4eced3016a11a35020ebf8454c762745a4f8c.
  Its licence and the source of what runs (cmd/dot, lib, plugin) are fetched into
  `catalog_upstream/graphviz`.
* The project's own Ubuntu 26.04 build is run unmodified (its dot program and libraries).
* GTS 0.7.6 (LGPL-2.0-or-later, Stephane Popinet and contributors), Ubuntu 26.04's build
  (libgts-0.7-5t64), is installed beside it for its neato-family layouts; its copyright
  notice is kept with it.

**Spec Kit v1.4.0**

* MIT, GitHub, Inc. https://github.com/github/spec-kit, commit
  0019fa14d12f45edabc2cc3176c9168a68bd0f97. What its package is built from is fetched into
  `catalog_upstream/spec-kit`.
* Its Python dependencies are hash-pinned in `adapters/spec_kit_adapter/requirements.lock`
  (typer, click, rich, pydantic, mcp and their dependencies; hatchling to build it).

**DuckDB v2.0.0**

* MIT, Copyright Stichting DuckDB Foundation. https://github.com/duckdb/duckdb, commit
  d54cbbe3df17e8e5ce68312f483b4155836112aa; its licence and README are in `catalog_upstream/duckdb`.
* The project's own command-line release builds are run unmodified (checked by the sha256
  GitHub records).
* Its extensions avro, delta, ducklake, encodings, excel, fts, iceberg, inet, lance, spatial,
  sqlite_scanner, tpcds, tpch, vortex and vss: MIT, the DuckDB Foundation's, downloaded
  unmodified (signed by the project) from extensions.duckdb.org at install, with the
  open-source libraries each builds in under their own licences (spatial: GDAL and PROJ MIT,
  GEOS LGPL-2.1; delta, lance and vortex: their Rust libraries, Apache-2.0 or MIT; SQLite:
  public domain; fts: the Snowball stemmers, BSD-3-Clause).

**OCRmyPDF v17.14.1**

* MPL-2.0, James R. Barlow and the OCRmyPDF contributors. https://github.com/ocrmypdf/OCRmyPDF,
  commit 3343116ba204c99c9fee762d538dc1b668711bfb. Run unmodified from `catalog_upstream/ocrmypdf`
  (three of its source files are MIT and its release notes CC-BY-SA-4.0, as their SPDX lines
  say; the licence texts are in `catalog_upstream/ocrmypdf/LICENSES`).
* Its Python dependencies, hash-pinned in `adapters/ocrmypdf_adapter/requirements.lock`:
  * pikepdf: MPL-2.0 (it bundles QPDF, Apache-2.0).
  * fpdf2 and img2pdf: LGPL-3.0, installed from PyPI unchanged and imported as libraries.
  * pypdfium2: Apache-2.0 or BSD-3-Clause; it bundles PDFium (BSD-3-Clause).
  * uharfbuzz: Apache-2.0. cryptography: Apache-2.0 or BSD-3-Clause. pillow: MIT-CMU.
    lxml, pycparser: BSD-3-Clause. pygments: BSD-2-Clause. packaging: Apache-2.0 or
    BSD-2-Clause. typing_extensions: PSF-2.0. The rest (pdfminer.six, pydantic, rich,
    fonttools, jsonschema and others): MIT.
* Tesseract 5.5.0 (Apache-2.0, the Tesseract contributors), as Ubuntu's own packages
  tesseract-ocr and libtesseract5 (5.5.0-1build1), with Leptonica 1.86.0 (BSD-2-Clause,
  Copyright (C) 2001 Leptonica) as libleptonica6; each package's copyright file is kept with
  it. Its other libraries are the computer's own.
* Tesseract's language data from tessdata_fast, commit
  87416418657359cb625c412a48b6e1d6d41c29bd (English, orientation and 16 more languages):
  Apache-2.0, Google and the Tesseract contributors.

**Excalidraw CLI 0.3.0**

* MIT, Copyright (c) 2026 Excalidraw. https://github.com/excalidraw/cli; its source is in
  `catalog_upstream/excalidraw-cli` at commit d1e716f1aef2c2417772366b3869bbaee7b385c6 (the master
  commit when 0.3.0 was published).
* Run unmodified from the npm registry (`adapters/excalidraw_cli_adapter/package-lock.json`)
  with playwright-core 1.63.0 (Apache-2.0). Its single-file build bundles the Excalidraw
  libraries and Mermaid-to-Excalidraw (MIT), @excalidraw/fractional-indexing (CC0-1.0), pako
  (MIT and Zlib) and other small libraries (MIT, ISC, Apache-2.0), every package its build's
  lockfile names, checked at npm; and Excalidraw's own fonts, as packaged with it.
* Excalidraw's fonts folder from the @excalidraw/excalidraw 0.18.1 npm package (MIT,
  Excalidraw), downloaded at install by its sha256: Xiaolai (its CJK font), Excalifont,
  Virgil, Nunito, Lilita One, Liberation Sans and Cascadia Code under SIL OFL-1.1, and Comic
  Shanns under MIT.
* It renders in Chrome Headless Shell 156.0.8078.4 and runs on Node 24.21.0, the same pinned
  builds as Playwright Test (see there).

**Penpot 2.19.2**

* MPL-2.0, Kaleidos and the Penpot contributors. https://github.com/penpot/penpot; its source
  is in `catalog_upstream/penpot` at commit 909a29cf50d180b7d4fbe4bd73746cb8604c68d8 (the 2.19.2 tag;
  a partial import: its licence, README, docker images, MCP server and plugin, and the parts
  its setup and export call). Its MCP server's `packages/server/package.json` says MIT; the
  repository's licence, and its published `@penpot/mcp` package's, is MPL-2.0.
* Run unmodified as Penpot's own official images at the 2.19.2 tag, each pulled by its digest
  and never changed, not redistributed by Haskap:
  * `docker.io/penpotapp/frontend`
    (sha256:27af83e128712c6e621afcbc4dbae5a607204f7acc89a9ae1245b5601b4a66a8): Penpot's web app
    (MPL-2.0) on nginx (BSD-2-Clause), with its Source Sans Pro fonts (SIL OFL-1.1);
  * `docker.io/penpotapp/backend`
    (sha256:b6c602504ca48ec99a25f6a5463c9aa4f4728ac9ed69e7d5d183fb4f779f5e4e): Penpot's server
    (MPL-2.0) on an OpenJDK runtime (GPL-2.0 with the Classpath Exception) and ImageMagick
    (ImageMagick License);
  * `docker.io/penpotapp/exporter`
    (sha256:60fdaddd4de2492e5fc5d21419a268374af83b5501c09b167cd2513d2c3e29d7): Penpot's
    exporter (MPL-2.0) on Node.js (MIT), with Playwright (Apache-2.0) and its Chromium build
    (BSD-3-Clause and the licences its credits list);
  * `docker.io/penpotapp/mcp`
    (sha256:94c6672072a1fbbdb5ff577375e96d3f67b3a67ecdcd8f81498c5ec27eba36f3): Penpot's MCP
    server (MPL-2.0) on Node.js (MIT);
  * its compose's PostgreSQL, `docker.io/postgres` 15.20
    (sha256:2663a9f0fde52de94f5dad3603a1942359f49472f1017c1a6d64f66bfedacb40, the PostgreSQL
    License), and Valkey, `docker.io/valkey/valkey` 8.1.11
    (sha256:8f836008e0986c36adf50da714c7060cf689dbb335f61fe077939d90fa650809, BSD-3-Clause).
  Each image's Debian base carries its packages under their own free licences.
* Its setup, workspace and export steps (`adapters/penpot_adapter/shim`) are Haskap's own,
  run by the exporter image's Node; nothing of Penpot is patched.

**Typst 0.15.1**

* Apache-2.0, Typst GmbH and the Typst contributors. https://github.com/typst/typst; its
  source is in `catalog_upstream/typst` at commit 9dfd3a08500b7896045f907433cf7b4b02434fad (the
  v0.15.1 tag), with its NOTICE (the parts under MIT and the other licences it names).
* Run unmodified as the project's own release build for each platform, downloaded from its
  GitHub release at install by its sha256; not redistributed by Haskap. Its Rust crates are
  each under their own open-source licence (MIT, Apache-2.0, BSD, Zlib and others), as its
  Cargo.lock names them. Its built-in fonts (from typst-assets): Libertinus Serif and New
  Computer Modern under SIL OFL-1.1 (New Computer Modern also GUST), DejaVu Sans Mono under
  the Bitstream Vera licence.
* Typst Universe packages a document names are the document's, downloaded by Typst from
  packages.typst.org at run time under their own licences; none ships with Haskap.

**Marp CLI 4.5.1**

* MIT, Copyright (c) 2018 Marp team. https://github.com/marp-team/marp-cli; its source is in
  `catalog_upstream/marp` at commit 7c07e0584ba8a92bf55c869cef4dabfbac00197c (the v4.5.1 tag).
* Run unmodified from the npm registry (`adapters/marp_adapter/package-lock.json`): Marp Core
  4.4 and Marpit (MIT), puppeteer-core and chromium-bidi (Apache-2.0), MathJax 3 (mathjax-full,
  Apache-2.0), markdown-it (MIT), argparse (Python-2.0) and the other packages its lockfile
  names (MIT, ISC, BSD, Apache-2.0), each checked against its integrity hash.
* What its decks load at run time, not shipped with Haskap: Twemoji's emoji pictures
  (CC-BY-4.0, jdecked/twemoji, from cdn.jsdelivr.net) and the gaia theme's Lato and Roboto
  Mono fonts (SIL OFL-1.1 and Apache-2.0, from fonts.bunny.net).
* It renders in Chrome Headless Shell 156.0.8078.4 and runs on Node 24.21.0, the same pinned
  builds as Playwright Test (see there).

**Slidev 53.1.0**

* MIT, Copyright (c) 2020-PRESENT Anthony Fu. https://github.com/slidevjs/slidev; its source
  is in `catalog_upstream/slidev` at commit b547b48fe86b60bd3a502d4217b33840273667dd (the v53.1.0
  tag), with its own agent skill (`skills/slidev`, MIT), offered read-only.
* Run unmodified from the npm registry (`adapters/slidev_adapter/package-lock.json`): Slidev's
  CLI, client, parser and its official themes (default, seriph, apple-basic, bricks,
  shibainu; MIT), Vue, Vite, Rolldown, Oxc and UnoCSS (MIT), Lightning CSS (MPL-2.0), Mermaid
  (MIT), KaTeX (MIT), Shiki (MIT), Monaco Editor (MIT), TypeScript (Apache-2.0), pdf-lib and
  pptxgenjs (MIT), playwright-chromium 1.63.0 (Apache-2.0), and the other packages its
  lockfile names (MIT, ISC, BSD, Apache-2.0, MPL-2.0; argparse Python-2.0; caniuse-lite's data
  CC-BY-4.0), each checked against its integrity hash. Iconify icon collections: Carbon
  (Apache-2.0), Phosphor (MIT), SVG Spinners (MIT), Material Design Icons (Apache-2.0), SVG
  Logos (CC0-1.0), Twemoji (CC-BY-4.0) and Unicons (Apache-2.0).
* What its decks load at run time, not shipped with Haskap: Google Fonts' web fonts (each under
  its own open licence, mostly SIL OFL-1.1), and PlantUML diagrams drawn by the PlantUML
  server (www.plantuml.com).
* It renders in Chrome Headless Shell 156.0.8078.4 and runs on Node 24.21.0, the same pinned
  builds as Playwright Test (see there).

## Catalog entries: trading

* **TradingAgents** (https://github.com/TauricResearch/TradingAgents), v0.7.1, commit
  c4544913a14e. Apache License 2.0, © Tauric Research and contributors. A copy is in
  catalog_upstream/tradingagents.
* **SEC EDGAR company facts** (data.sec.gov, www.sec.gov): US Government works in the
  public domain, in adapters/tradingagents_adapter/snapshot.
* **zipline-reloaded** 3.2.1 (https://github.com/stefan-jansen/zipline-reloaded, commit
  f131a72e2705). Apache License 2.0, © Quantopian Inc., Stefan Jansen and the zipline
  contributors (its AUTHORS file). Its source and licence are kept unmodified in
  catalog_upstream/zipline-reloaded; it runs as the project's own 3.2.1 wheel, downloaded from PyPI
  at install by its sha256, not redistributed.
  * Its dependencies, as wheels pinned by hash in
    `adapters/zipline_reloaded_adapter/requirements.lock` (70), downloaded at install:
    empyrical-reloaded 0.7.1 (Apache-2.0), exchange-calendars 4.13.2 (Apache-2.0),
    bcolz-zipline 1.13.0, NumPy, pandas, SciPy, statsmodels, PyTables, h5py, Bottleneck,
    numexpr, NetworkX, patsy, Click, toolz (BSD), SQLAlchemy, Alembic, lru-dict, iso3166,
    pyluach, korean-lunar-calendar (MIT), intervaltree, requests, tzdata (Apache-2.0),
    iso4217 (public domain), matplotlib (its PSF-style licence) and the rest MIT, BSD or
    Apache-2.0; certifi is MPL-2.0.
  * The package itself carries two small data files of its own, as its source and every
    wheel do: `zipline/resources/market_data/SPY_benchmark.csv` (SPY daily returns,
    1993 to 2018) and `treasury_curves.csv` (US Treasury yield curves, 1990 to 2017).
    Haskap never reads them: a backtest's benchmark is one of your own symbols, or none.
  * No market data comes with the entry or is downloaded: the person gives their own.

## Catalog entries: orchestrators

**Bernstein** v3.24.1 (https://github.com/sipyourdrink-ltd/bernstein, commit
9c27d9977227594dd40dd2820153256c9500421e).

* Copyright Alex Chernysh and contributors. Apache License 2.0; its NOTICE file is kept in
  catalog_upstream/bernstein/NOTICE.
* Run unmodified from its release wheel. The source import is partial: src, templates and
  its build inputs.
* Its 86 dependencies are pinned by hash in adapters/bernstein_adapter/requirements.lock.

## Catalog entries: games and 3D

* **godogen** (https://github.com/htdt/godogen, commit
  40542b6c8efbdc40112c2b004fbaa6d67141846d): © 2026 Alex Ermolov, MIT. Source at
  catalog_upstream/godogen, run unmodified.
* **MCP for Blender** (formerly blender-mcp; https://github.com/ahujasid/mcp-for-blender, commit
  8f40787fbde8e6d8fe51c5a3553e5635fff40d2b): © 2025 Siddharth Ahuja, MIT. Source at
  catalog_upstream/blender-mcp. Its MCP server's Python dependencies are pinned by hash in
  `adapters/blender_mcp_adapter/requirements.lock`; they include mcp, httpx, pydantic,
  starlette and uvicorn, under their own MIT, BSD and Apache-2.0 licences.
* **Godot Engine 4.7.2** and its export templates: © Juan Linietsky, Ariel Manzur and
  contributors, MIT. Downloaded unmodified from godotengine/godot-builds at install.
* **Blender 5.2.4**: © Blender Foundation, GPL-2.0-or-later. Downloaded unmodified from
  download.blender.org at install; not redistributed by Haskap.
* **Godot Engine 4.7.2, .NET build** (with GodotSharp and its NuGet packages): MIT, as above.
  Downloaded unmodified from godotengine/godot-builds at install, for godogen's C# target.
* **.NET SDK 9.0.319**: © .NET Foundation and Contributors, MIT (its third-party notices in
  the SDK's ThirdPartyNotices.txt). Downloaded unmodified from Microsoft's builds at install.
* **Rust 1.99.1** (rustc, its standard library, Cargo, rustfmt): © The Rust Project
  Developers, MIT or Apache-2.0. Downloaded unmodified from static.rust-lang.org at install.
* **alsa-lib 1.2.15.3 and libudev (systemd 259.9)**: LGPL-2.1-or-later. Ubuntu 26.04's
  packages (libasound2-dev, libasound2t64, libudev-dev, libudev1), downloaded unmodified from
  archive.ubuntu.com at install, for Bevy's builds to link against.
* **Node.js 24.21.0** and the **Chrome Headless Shell 156**: as listed for the entries that
  pin them; godogen's web targets use the same pins.
* A godogen game's own libraries (crates, npm and NuGet packages) are the game's, installed
  by its build from their registries under their own licences; none ships with Haskap.
* **Poly Haven** assets (HDRIs, textures, models) that Blender MCP imports on request: CC0
  1.0 (public domain), downloaded from Poly Haven at run time; none ships with Haskap.

The entries below install a publisher's own program, which Haskap downloads from that
publisher at install and never carries. Each is **non-free and not part of Haskap**; nothing
in Haskap requires it. The skill SteamCMD gives is Game Dev Skills' (awesome-gamedev-agent-skills,
Apache-2.0, above), read unmodified from that pack's pinned source; the Android SDK is what
Android Skills (below) needs.

* **Android SDK** (Google LLC), a program Android Skills needs (adapters/index.yaml
  requirements; until 2026-11 an entry of its own). Google's Android Software Development Kit
  License Agreement (LicenseRef-Android-SDK-License), which allows the SDK only for making apps
  for Android and which the person reads and accepts in Android Skills' Setup before anything
  is installed. Its record,
  `nonfree_upstream/android-sdk`, is the agreement's text (`TERMS.txt`, dated 2019-01-16), as
  Google's https://dl.google.com/android/repository/repository2-3.xml gives it (its
  `<license id="android-sdk-license">`), pinned by sha256
  1f8729233617b193fd619213792ae16a41b95d2bbbf525dfe66998252ba68b16. Installed on Linux x86-64
  from Google's own downloads, each by sha256: the command-line tools, platform-tools r37.0.1,
  build-tools 36, the Android 36 and 37 platforms, NDK r27c and CMake 3.22.1, with Eclipse
  Temurin JDK 17.0.21.1 (GPL-2.0 with the Classpath exception, the Eclipse Adoptium project),
  downloaded from Adoptium's GitHub release. The agreement names no copyright line.
* **SteamCMD** (Valve Corporation). The Steam Subscriber Agreement
  (LicenseRef-Steam-Subscriber-Agreement). Its record, `nonfree_upstream/steamcmd`, is the
  agreement's text (`TERMS.html`, last updated 2026-09-10), as
  https://store.steampowered.com/subscriber_agreement/english/ gives it (its `ssa_body`
  element), pinned by sha256 629ad7b9c489210d5f26a585cf975c09c3597dae6c368083e454dd64edc60d91.
  Valve's bootstrappers for Linux and macOS are downloaded from Valve's CDN at install, each by
  sha256; SteamCMD then updates itself, as Valve publishes it, in its own account folder. On
  Linux it runs on Ubuntu 26.04's i386 glibc 2.43 (LGPL-2.1-or-later), libgcc-s1 (GPL-3.0 with
  the GCC runtime library exception) and zlib 1.3.1 (Zlib), downloaded from archive.ubuntu.com
  by sha256. It gives Game Dev Skills' steam-publish skill.

## Catalog entries: media

* **kokoro-onnx** 0.6.1 (thewh1teagle): MIT, https://github.com/thewh1teagle/kokoro-onnx, commit
  659b166caeabd56004f648e1e86a1f01d57eaf93 (the v0.6.1 tag), in `catalog_upstream/kokoro-onnx`.
  * **Kokoro-82M v1.0** weights and voices (hexgrad): Apache-2.0, as the int8 ONNX export
    from kokoro-onnx's `model-files-v1.1` release.
  * Installed as wheels and run unmodified, both loaded by kokoro-onnx:
    espeakng-loader 0.2.4, which bundles espeak-ng (GPL-3.0-or-later), and phonemizer
    3.6.0 (GPL-3.0).
  * onnxruntime 1.31.0: MIT.
* **Manim** v0.22.1 (3Blue1Brown LLC and the Manim Community Developers): MIT,
  https://github.com/ManimCommunity/manim; its source is in `catalog_upstream/manim` at commit
  16ea443e2a5f1d79db0a721161411ce916d6e733 (the v0.22.1 tag).
  * Run unmodified as Manim's own image, `docker.io/manimcommunity/manim` at the v0.22.1 tag,
    pulled by its digest (sha256:af29da8765a26ab1f9f1d61d401e95d50520753634ed8e343fd5c05283a459e7)
    and never changed: built by the Manim project from its `docker/Dockerfile` on Debian
    (`python:3.14-slim`), with Python 3.14 (PSF), Manim and the Python packages its `uv.lock`
    pins, each under its own licence (pycairo LGPL-2.1 or MPL-1.1, ManimPango MIT, PyAV
    BSD-3-Clause with the FFmpeg libraries its wheel carries, LGPL-2.1 or later and GPL parts,
    NumPy BSD-3-Clause, Pillow MIT-CMU, moderngl MIT, JupyterLab BSD-3-Clause and the
    others), Debian's Cairo (LGPL-2.1 or MPL-1.1), Pango (LGPL-2.0 or later), Mesa (MIT),
    Ghostscript (AGPL-3.0) and Noto fonts (OFL-1.1), and TeX Live 2025 (each package under its
    own free licence, most of them LPPL-1.3c; https://tug.org/texlive/copying.html).
  * The TeX packages its image lacks, from TeX Live 2025's frozen final archive, each by
    sha256, unmodified: ctex 2.5.10, xeCJK 3.9.1, zhnumber 3.0 and tools (LPPL-1.3c), and the
    Fandol fonts 0.3 (GPL).
* **MLT** v7.42.0 (Meltytech, LLC and the MLT contributors): LGPL-2.1 (some of its modules
  GPL-2.0 or GPL-3.0, in its `GPL` and `GPLv3`), https://github.com/mltframework/mlt; its
  source is in `catalog_upstream/mlt` at commit 11e84ecf42e1a7bc885953afa58ba35d228a76ad (the v7.42.0
  tag).
  * Run unmodified as the MLT project's own image, `docker.io/mltframework/melt` at the
    v7.42.0 tag, pulled by its digest
    (sha256:37c16601f0870721d778fb3e0e24a507577fb15879097610bd8345ed7a5dd55d) and never
    changed: built by the MLT project from its `Dockerfile` on Ubuntu 24.04, with melt and its
    modules, the FFmpeg n9.0 build its build script makes (GPL, with libx264 and libx265,
    GPL-2.0, and libvpx, BSD-3-Clause), frei0r (GPL-2.0), vid.stab (GPL-2.0), Rubber Band
    (GPL-2.0), Glaxnimate (GPL-3.0), Qt 6 (LGPL-3.0), SDL 2 (Zlib), Xvfb (MIT), dumb-init
    (MIT), Ubuntu's LADSPA, LV2 and VST audio plugins (GPL) and fonts (each under its own free
    licence).
* **MoneyPrinterTurbo** v1.3.10 (harry0703): MIT, https://github.com/harry0703/MoneyPrinterTurbo,
  commit 8b0206be2c7977e3bc3cf25ff99a2adc3c9c65f9, in `catalog_upstream/moneyprinter-turbo`
  (partial).
  * Be Vietnam Pro fonts: OFL-1.1.
  * MoviePy 2.2.1: MIT.
  * imageio-ffmpeg 0.6.0: BSD-2-Clause. It bundles an FFmpeg 7.0.2 build (GPL, with
    libx264).
  * edge-tts 7.3.1: LGPL-3.0, installed but not used.
  * khatt 0.4.0, with uharfbuzz and freetype-py, as pinned in its own lockfile.
* **Motion Canvas** v3.17.2 (the Motion Canvas contributors): MIT,
  https://github.com/motion-canvas/motion-canvas; its source is in `catalog_upstream/motion-canvas` at
  commit e735a995aa738ca682feb4204a39ee7db7b5d279 (the v3.17.2 tag).
  * Run unmodified from the npm registry (`adapters/motion_canvas_adapter/package-lock.json`):
    @motion-canvas/core, 2d, ui, vite-plugin and ffmpeg 3.17.2 (MIT), Vite 4.5.14 and esbuild
    0.18.20 (MIT), TypeScript 5.9.3 (Apache-2.0), MathJax 3 (mathjax-full, Apache-2.0),
    playwright-core 1.63.0 (Apache-2.0), fluent-ffmpeg (MIT), and the other packages its
    lockfile names (MIT, ISC, BSD-3-Clause, Apache-2.0).
  * @ffmpeg-installer/ffmpeg and @ffprobe-installer/ffprobe (LGPL-2.1), with their Linux
    x86-64 builds of FFmpeg 4.1 and FFprobe (GPL-3.0), which its video exporter runs.
  * It renders in Chrome Headless Shell 156.0.8078.4 and runs on Node 24.21.0, the same
    pinned builds as Playwright Test (see there).
* **HyperFrames** v0.9.85 (HeyGen and the HyperFrames contributors): Apache-2.0,
  https://github.com/heygen-com/hyperframes; its source is in `catalog_upstream/hyperframes` at
  commit a4d96cdb312ee2c5647ad3ecc2bd7b6cdb49aeb5 (the v0.9.85 tag).
  * Run unmodified from the npm registry (`adapters/hyperframes_adapter/package-lock.json`): the
    `hyperframes` 0.9.85 package (Apache-2.0) and the packages its lockfile names (MIT, ISC,
    Apache-2.0, BSD-3-Clause, CC0-1.0 for mdn-data), with puppeteer-core and esbuild.
  * It renders in Chrome Headless Shell 156.0.8078.4 and runs on Node 24.21.0, the same pinned
    builds as Playwright Test (see there), and encodes with FFmpeg and FFprobe 9.0.2
    (GPL-3.0-or-later, from the PyPI wheel portable-ffmpeg-full 0.5.0 Haskap pins; see FFmpeg).
* **VHS** v0.12.1 (Charmbracelet, Inc): MIT, https://github.com/charmbracelet/vhs; its source
  is in `catalog_upstream/vhs` at commit 24fa2254a9806091e6ee6a980e9f3bcfe0a9ba53 (the v0.12.1 tag).
  Its release build (Go, with go-rod, MIT, and its other Go modules under MIT, BSD and
  Apache-2.0 licences) is downloaded unmodified from its GitHub release at install.
  * ttyd 1.7.7 (Shuanglei Tao): MIT, https://github.com/tsl0922/ttyd; its static build
    (with libwebsockets, MIT, libuv, MIT, and json-c, MIT) downloaded unmodified from its
    GitHub release at install.
  * The same FFmpeg 4.1 build (GPL-3.0) as Motion Canvas's, from the
    @ffmpeg-installer/linux-x64 4.1.0 npm tarball, and the same Chrome Headless Shell
    156.0.8078.4 as Playwright Test (see there), each run unmodified.
* **VideoLingo** v3.2.0 (Huanshere and the VideoLingo contributors): Apache-2.0,
  https://github.com/Huanshere/VideoLingo; its source is in `catalog_upstream/videolingo` at commit
  96d3fd20ad86aaa037e3c337041e700ba3f2ac14 (the v3.2.0 tag), with its own fonts (Noto Sans,
  Roboto and Pretendard, OFL-1.1, their licences in its fonts/licenses).
  * Qwen3-ASR 0.6B and Qwen3-ForcedAligner 0.6B weights (the Qwen team, Alibaba Cloud):
    Apache-2.0, from Hugging Face at the pinned revisions; qwen-asr 0.0.6 (Apache-2.0),
    Transformers 4.57.6 and Accelerate 1.12.0 (Apache-2.0), PyTorch 2.8.0's CPU builds
    (BSD-3-Clause), silero-vad 6.2.3 and its bundled model (MIT).
  * spaCy 3.8 (MIT) and 16 of its pipelines 3.8.0: English, German, Russian and Chinese (MIT),
    Spanish and Polish (GPL-3.0), French (LGPL-LR), Japanese, Korean, Portuguese, Dutch,
    Swedish, Danish, Finnish, Romanian and Macedonian (CC BY-SA 4.0); with sudachipy and
    SudachiDict (Apache-2.0), spacy-pkuseg (MIT) and pymorphy3 (MIT).
  * nagisa (MIT) and soynlp (GPL-3.0), which qwen-asr imports; syllables (GPL-3.0) with
    cmudict (GPL-3.0 code, BSD data); gradio (Apache-2.0), installed for qwen-asr, unused.
  * Noto Sans SC, TC, HK and JP (OFL-1.1), from google/fonts at the commit VideoLingo names.
  * Kokoro TTS for its dubbing: the same kokoro-onnx, Kokoro-82M files, espeak-ng and
    phonemizer as Kokoro TTS's entry (see there); edge-tts 7.3.1 (LGPL-3.0), installed
    because it is imported, never used.
  * FFmpeg and FFprobe 9.0.2 (GPL-3.0-or-later), from the same `portable-ffmpeg-full` 0.5.0
    wheel as Haskap's own FFmpeg, with its licence and `SOURCE.txt` (see "Installed, not
    included").
  * Its other dependencies, each hash-pinned in `adapters/videolingo_adapter/requirements.lock`,
    under MIT, BSD, Apache-2.0, ISC, PSF, MPL-2.0 and LGPL licences.
* **Podcastfy** 0.4.3 (Tharsis T. P. Souza and the Podcastfy contributors): Apache-2.0, with
  its NOTICE, https://github.com/souzatharsis/podcastfy; its package and guides are in
  `catalog_upstream/podcastfy` at commit cc3b30c08312074accdfb1e7b4769a660919652a (its 0.4.3 release).
  * Its two conversation prompts (souzatharsis/podcastfy_multimodal_cleanmarkup and
    podcastfy_longform on LangChain Hub, the project author's), as LangSmith's public API
    serves the commits its config names, fetched at install and pinned by sha256.
  * LangChain 0.3 and LangSmith (MIT), LiteLLM 1.80.0 (MIT), the OpenAI Python library
    (Apache-2.0), PyMuPDF 1.28.2 (AGPL-3.0, run unmodified), BeautifulSoup (MIT), pydub
    (MIT); installed because they are imported, never used: elevenlabs (MIT), edge-tts
    (LGPL-3.0), google-genai and google-cloud-texttospeech (Apache-2.0),
    youtube-transcript-api (MIT) and playwright (Apache-2.0, no browser).
  * Kokoro TTS for its two voices: the same kokoro-onnx, Kokoro-82M files, espeak-ng and
    phonemizer as Kokoro TTS's entry (see there).
  * FFmpeg and FFprobe 9.0.2 (GPL-3.0-or-later), from the same `portable-ffmpeg-full` 0.5.0
    wheel as Haskap's own FFmpeg, with its licence and `SOURCE.txt` (see "Installed, not
    included").
  * Its other dependencies, each hash-pinned in `adapters/podcastfy_adapter/requirements.lock`,
    under MIT, BSD, Apache-2.0, ISC, PSF and MPL-2.0 licences.

**Strudel 1.3.0**

* AGPL-3.0-or-later, Felix Roos, Alex McLean and the Strudel contributors.
  https://codeberg.org/uzu/strudel; its packages and documentation pages are in
  `catalog_upstream/strudel` at commit f610965f4332837febe45743105da170e8b331ed (the commit its 1.3.0
  npm packages were published from), with its LICENSE. The owner chose to offer it, run
  unmodified.
* Run unmodified from the npm registry (`adapters/strudel_adapter/package-lock.json`):
  @strudel/web, @strudel/repl and Strudel's other packages, superdough, supradough and
  Kabelsalat (AGPL-3.0-or-later), Hydra (hydra-synth, AGPL), @csound/browser 6.18.7
  (LGPL-2.1), playwright-core 1.63.0 (Apache-2.0), and the other packages its lockfile names
  (MIT, ISC, BSD, Apache-2.0, 0BSD, BlueOak-1.0.0), each checked against its integrity hash.
  Haskap's renderer (`adapters/strudel_adapter/render.mjs`) serves them to the browser as
  they are and calls Strudel's own export (renderPatternAudio).
* What its patterns load at run time, not shipped with Haskap: the sample banks Strudel's REPL
  names (felixroos/dough-samples, whose maps name no licence of their own, pointing to the
  Tidal drum machines, Dirt-Samples, VCSL (CC0-1.0), the Salamander Grand Piano (CC-BY-3.0)
  and the mridangam set; tidalcycles/uzu-drumkit, Unlicense), the General MIDI soundfonts
  (felixroos/webaudiofontdata, MIT), and any GitHub sample pack or Csound orchestra a pattern
  names, each under its own terms.
* It renders in Chrome Headless Shell 156.0.8078.4 and runs on Node 24.21.0, the same pinned
  builds as Playwright Test (see there).

## Catalog entries: host agents and browser testing

* **Codex CLI** 0.171.0 (codex; https://github.com/openai/codex, commit
  ccf9be8cc458bd6b8336fe84d68d8893f2691a5e, the rust-v0.171.0 tag): Apache-2.0, Copyright 2025
  OpenAI. Its source is kept unmodified in `catalog_upstream/codex`, with its NOTICE (code
  derived from Ratatui, MIT, Copyright (c) 2016-2022 Florian Dehau and Copyright (c) 2023-2025
  The Ratatui Developers) in `catalog_upstream/codex/NOTICE`. Run unmodified as OpenAI's own
  npm build (`@openai/codex`, as `config/toolchains.yaml` codex pins it; see "Installed, not
  included").
* **Claude Code** 2.1.328 (claude-code): Anthropic's own licence, not open source; see
  "Installed, not included". **Non-free, not part of Haskap**; downloaded from its publisher
  and never carried. It has no source record.
* **OpenCode** v2.2.7 (https://github.com/anomalyco/opencode, commit
  fedc6f208aa2bd54c1019227214568083f6380ad): MIT, © 2025 opencode. Its release build is run
  unmodified; its source is kept in part under `catalog_upstream/opencode`.
* **ripgrep** 15.1.0: Unlicense OR MIT, Andrew Gallant. Downloaded at install.
* **Playwright** (`@playwright/test`, `playwright`, `playwright-core`) 1.64.1
  (https://github.com/microsoft/playwright, commit cfe490d941f992655948eee8fd4fd94e1c4234bf):
  Apache-2.0, © Microsoft Corporation. Its `LICENSE` and `NOTICE` are in
  `catalog_upstream/playwright-test`.
* **Chrome Headless Shell** 156.0.8078.4 (Chrome for Testing): under Google's licence
  terms, plus the `LICENSE.headless_shell` shipped in its archive. Downloaded at install,
  not redistributed. For Linux x86-64 and ARM64 and macOS (Intel and Apple silicon), each build
  by the sha256 of the zip Chrome for Testing publishes (its MD5 checked against Google's own
  record); Node.js likewise for each, as `config/toolchains.yaml` pins it.
* **Node.js** 24.21.0: MIT. Its `LICENSE` is kept in the installation.

**Ralph Orchestrator** v2.12.0 (https://github.com/mikeyobrien/ralph-orchestrator, commit
7d36cc76495e2145699d0191d35414f0e9d7a801).

* MIT License, Copyright (c) 2025 Ralph Orchestrator Contributors.
* The source is kept unmodified in catalog_upstream/ralph-orchestrator.
* It runs as the project's own release build, installed as pinned by sha256, which ships
  the same LICENSE. Its build entry point runs the code-assist hat collection built into that
  binary, unmodified.

**Gas Town** v1.2.1 (https://github.com/gastownhall/gastown, commit
319d33a91b2deca59bba6dd26be6b9daf8eaacf6).

* MIT License, Steve Yegge and contributors. Run unmodified, as its release binary.
  Not listed in the catalog (it does not work on the ChatGPT plan); its source is kept
  unmodified in catalog_upstream/gastown, and its adapter in adapters/gastown_adapter.
* **beads** v1.0.4 (https://github.com/gastownhall/beads): MIT, release binary.
* **Dolt** v2.7.3 (https://github.com/dolthub/dolt): Apache-2.0, DoltHub. Release binary;
  its `LICENSES` file is kept in the installation.
* **tmux** 3.6a (ISC), **libevent-core** 2.1.12 (BSD-3-Clause) and **sqlite3** 3.46.1
  (public domain): Ubuntu 26.04 packages, downloaded at install, not redistributed.

**Gas City** v1.5.1 (https://github.com/gastownhall/gascity, commit
4f698fe2a7eefae49e545c5e38189f1b63fb9b39).

* MIT License, Copyright (c) 2026 Gas City Contributors. Run unmodified, as its release
  binary, which bundles its Gastown pack; its source is kept unmodified in
  catalog_upstream/gascity, and its adapter in adapters/gascity_adapter.
* **beads** v1.3.2 (https://github.com/gastownhall/beads): MIT, release binary.
* **Dolt** v2.7.3 (https://github.com/dolthub/dolt): Apache-2.0, DoltHub. Release binary.
* **tmux** 3.6a (ISC), **libevent-core** 2.1.12 (BSD-3-Clause), **jemalloc** 5.3.0
  (BSD-2-Clause), **jq** and **libjq** 1.8.1 (MIT), **Oniguruma** 6.9.10 (BSD-2-Clause),
  **lsof** 4.99.4 (its own permissive licence) and **libtirpc** 1.3.7 (BSD-3-Clause): Ubuntu
  26.04 packages, downloaded at install, not redistributed.

**Android Skills** (https://github.com/android/skills) v1.0.24, commit
7f7b21730a605d112ca9f79b6e40105ce7b670ee.

* Apache License 2.0 (`LICENSE.txt`), Google LLC; its Kotlin samples and Perfetto's
  `trace_processor` script carry The Android Open Source Project's Apache-2.0 headers. Kept
  unmodified in catalog_upstream/android-skills (41 of its 42 skills offered; android-cli is not).
* It needs Google's Android SDK (non-free, above), installed with it once the person accepts
  Google's licence agreement.
* Its r8-analyzer skill's protobuf 6.33.6 (BSD-3-Clause) is installed from PyPI by hash
  (adapters/android_skills_adapter/requirements.lock).

**Godot AI** (https://github.com/hi-godot/godot-ai) v4.4.1, commit
643c64f3edf984a9668b3043f4d20ebb2bbec6b6.

* MIT License, Copyright (c) 2025 Godot AI contributors. Kept unmodified in catalog_upstream/godot-ai.
* Its editor plugin (plugin/addons/godot_ai, MIT) is copied unmodified into the user's
  project at run time.
* Its server's Python dependencies are installed from PyPI by hash
  (adapters/godot_ai_adapter/requirements.lock) and are under their own licences.
* It uses the same pinned Godot Engine 4.7.2 build (MIT) as godogen.

**text-to-cad** (https://github.com/earthtojake/text-to-cad) v0.11.10, commit
337ac4e3c820d37b14eff30f337f82fbf75343c6.

* MIT License, Copyright (c) 2026 Thompson Labs LLC. Its packages and skills are kept
  unmodified in catalog_upstream/text-to-cad.
* Its engine is the project's own wheels of the release (cad, cad-server, cad-mcp, MIT),
  installed from PyPI by hash (adapters/text_to_cad_adapter/requirements.lock), with its
  dependencies under their own licences, among them:
  * build123d 0.13.0, Apache-2.0;
  * OCP 8.0.1.1 (cadquery-ocp-novtk), Apache-2.0, which carries Open CASCADE Technology
    8.0.1 (LGPL-2.1 with the Open CASCADE exception) and OpenEXR (BSD-3-Clause) as shared
    libraries, used unmodified;
  * numpy, scipy, scikit-learn, shapely and matplotlib (BSD-style), ezdxf, lib3mf and
    pygltflib (MIT or BSD), and uv (MIT or Apache-2.0).

**ppt-master** (https://github.com/hugohe3/ppt-master) v6.9.0, commit
ce92fb43e4ade9c701f4c869e286f13fce743c72.

* MIT License, Copyright (c) 2025-2026 Hugo He. Its skill (skills/ppt-master, with its own
  LICENSE and sponsors files) is kept unmodified in catalog_upstream/ppt-master.
* Its scripts' packages are installed from PyPI by hash
  (adapters/ppt_master_adapter/requirements.lock), under their own licences: python-pptx,
  PyYAML, openpyxl, markdownify and beautifulsoup4 (MIT); Pillow (MIT-CMU); numpy, lxml and
  skia-pathops (BSD-3-Clause); XlsxWriter and mammoth (BSD-2-Clause); uharfbuzz
  (Apache-2.0, with HarfBuzz under its MIT-style licence); its document converters' PyMuPDF
  1.28.2 (AGPL-3.0, Artifex; installed from PyPI unchanged and imported as a library, not
  redistributed) and nbconvert with its Jupyter dependencies (BSD-3-Clause, with jinja2,
  bleach, mistune and the rest under BSD, MIT or Apache-2.0).

**auto-editor** (https://github.com/WyattBlue/auto-editor) 31.9.0, commit
1fb5d4939ee2632674d2de117a434622443a0acb.

* The Unlicense (public domain dedication), WyattBlue and the auto-editor contributors. Its
  source at that commit, with its skills and example clip, is kept unmodified in
  catalog_upstream/auto-editor.
* The project's own release builds are downloaded at install (each checked against the
  sha256 GitHub records for it), not copied into the repository, and run unmodified. Each
  build links FFmpeg with x264 and x265 (GPL-2.0-or-later), so a build as a whole is under
  the GPL; it also carries libvpx, dav1d, SVT-AV1, opus, LAME, zlib, FreeType, FriBidi,
  HarfBuzz, libunibreak, libass and whisper.cpp under their own licences, as its build file
  (catalog_upstream/auto-editor/ae.nimble) lists them with their sources.

**claude-seo** (https://github.com/AgriciDaniel/claude-seo) v2.6.1, commit
2e40a5fa6220fc846fcc56d666831fd1315bedc7.

* MIT License, Copyright (c) 2026 agricidaniel. Its scripts and its seo-page skill are kept
  unmodified in catalog_upstream/claude-seo.
* Its scripts' packages are installed from PyPI by hash
  (adapters/claude_seo_adapter/requirements.lock), under their own licences: requests,
  trafilatura, htmldate, courlan, regex and tzdata (Apache-2.0); beautifulsoup4, urllib3,
  charset-normalizer, pytz and tzlocal (MIT); lxml, lxml-html-clean, babel, dateparser, idna
  and python-dateutil (BSD-3-Clause); jusText (BSD-2-Clause); certifi (MPL-2.0); tld
  (MPL-1.1, GPL-2.0 or LGPL-2.1-or-later, used under MPL-1.1).

**AIDE ML** (https://github.com/WecoAI/aideml), v0.2.2, commit
6568c8bc27af51fe90ac83cdc87eb59512e4f527. MIT License, Copyright Weco AI. Run unmodified;
its source is fetched at install. Its environment's wheels are pinned by hash in
`adapters/aide_adapter/requirements.lock`, among them **PyTorch** 2.9.0 and **torchvision**
0.24.0 (BSD-3-Clause, © the PyTorch contributors; the PyTorch project's own CPU-only builds,
downloaded unmodified from download.pytorch.org at install) with sympy, mpmath, networkx,
Jinja2 and fsspec (BSD) and filelock (Unlicense).


## Project memory

Project memory (`harness/memory/`) adds no third-party component: it is Haskap's own code on
Python's built-in SQLite (public domain). No memory engine, embedding model or other model is
installed for it. Graphiti, Mem0 and Cognee were evaluated and not adopted; if one is adopted later, it comes in as a catalog entry with its notices here.

## Conversation memory

* **LangMem** 0.0.30. Copyright (c) 2025 LangChain. MIT License; the full text is in
  `system_upstream/langmem/LICENSE`. Source: https://github.com/langchain-ai/langmem at
  41a6c3b39c94e47ebe8c20be6d4898a193c73e42, the commit that set version 0.0.30 (the
  repository has no release tags; its source there is file for file the 0.0.30 wheel on PyPI).
  Kept unmodified in `system_upstream/langmem/` (the repository keeps its record); installed
  from PyPI by hash through `requirements.lock`, not redistributed.
* Its dependencies, installed the same way: langchain 1.5.2, langchain-anthropic 1.7.12,
  langchain-openai 1.8.5, trustcall 0.0.39 and dydantic 0.0.8 (all MIT), with the LangGraph
  host's packages above. Haskap uses LangMem's rolling summary and its memory search tool
  (`harness/haskap_agents/recall.py`); it gives LangMem no provider client: the summary is
  written by the conversation's own connection, and the search is keyword search (SQLite FTS5,
  BM25) in Haskap's own store, with no embedding model. LangSmith tracing is never turned on.
