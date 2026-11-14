# Third-party notices

Haskap itself is under the Apache License 2.0 ([`LICENSE`](LICENSE)). The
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

**Catalog entries**, each in `oss/<id>/`, unmodified at the upstream commit its
`.haskap-upstream.json` records (with a hash of the whole tree, checked before
every install and by the test suite). Their dependencies are installed from the
adapter's hash-locked lockfile (`adapters/<id>_adapter/`), each under its own
licence.

- **mini-swe-agent** v2.4.6, in `oss/mini-swe-agent/`. Copyright (c) 2025
  Kilian A. Lieret and Carlos E. Jimenez. MIT License; the full text is in
  [`oss/mini-swe-agent/LICENSE.md`](oss/mini-swe-agent/LICENSE.md). Source:
  https://github.com/SWE-agent/mini-swe-agent at
  a83fcae82d2a08f0ee0c688f9d137b3566c097f8.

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
| Claude Code | `config/toolchains.yaml` | npm, `@anthropic-ai/claude-code-linux-x64` (x86-64) or `@anthropic-ai/claude-code-linux-arm64` (ARM64); on a Mac `@anthropic-ai/claude-code-darwin-arm64` or `-darwin-x64` | Anthropic's own licence (`LICENSE.md` in the package); not open source |
| pnpm | `config/toolchains.yaml` | npm, `pnpm` | MIT |
| Google Chrome | current stable | Google's apt repository | Google's terms of service |
| Caddy (only when the HTTPS gateway is turned on) | `caddy:2` image | Docker Hub | Apache-2.0 |
| The CAD tools | `config/toolchains.yaml`, `config/cad/requirements.txt` and `config/cad/licences.yaml` | official wheels and npm: see [The CAD tools](#the-cad-tools) | the declared upstream-component policy: see below |
| The document readers | `config/documents/readers.txt` and `config/cad/licences.yaml` | PyPI wheels: see [The document readers](#the-document-readers) | the same declared policy: see below |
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
| Python packages in `requirements.lock` (194, less those in `config/lock-excludes.txt`) | pinned there | PyPI, each checked against its hash by the pinned uv | each package's own, in `python/lib/python3.12/site-packages/*.dist-info/`; the non-permissive ones are listed above |
| OpenHands Software Agent SDK packages | `vendor/openhands-sdk` | built from this repository | MIT |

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
Apache-2.0 documentation and examples in `upstream/`, Haskap's recipes and the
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
| pypdf (PDF text) | 6.16.1 (the version `requirements.lock` pins) | PyPI wheel | BSD-3-Clause |
| openpyxl (Excel workbooks) | 3.1.5 | PyPI wheel | MIT |
| et-xmlfile (used by openpyxl) | 2.0.0 | PyPI wheel | MIT; it holds code from the Python standard library under the Python Software Foundation License, whose text it includes |

Word (.docx), OpenDocument (.ods) and CSV files, the SQL queries and the
charts use only the Python standard library (`sqlite3` with SQLite, which is
in the public domain) and Haskap's own code. The charts' PNG text is drawn
with Haskap's own stroke font; no font file is used.

## The writing and diagram tools

`./setup.sh install writing` installs pinned offline tools into their own
folder under the toolchains folder (never `.venv`). Tectonic 0.17.0 is MIT;
Graphviz 16.1.0 is EPL-2.0; Mermaid CLI 12.0.0 and Puppeteer 25.10.0 are MIT.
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
