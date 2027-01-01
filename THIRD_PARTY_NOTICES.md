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
CodeQL, GitHub Copilot CLI, MotherDuck's extension, opengrep-rules, SteamCMD, the Unity CLI and Paper2All), are downloaded from their publishers at
install and never carried.
Nothing in Haskap requires any of them. Every entry ships its licence text word for word, in
its upstream folder. Which licences are free is decided by one list,
`harness/entries/areas.py` ([Free and non-free entries](docs/guides/entries.md#free-and-non-free-entries)).

## Included in this repository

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
  Its inspector's terminal on Windows: ttyd 1.7.7 (Shuanglei Tao, MIT,
  https://github.com/tsl0922/ttyd; its static build, with libwebsockets, libuv and json-c, MIT),
  and its JSON viewer jless
  0.9.0 (Paul Julius Martinez, MIT, https://github.com/PaulJuliusMartinez/jless; its Linux
  x86-64 build), each downloaded unmodified from its GitHub release at install. The SWE-bench
  datasets and instance images its benchmark reads are fetched by the run from the Hugging
  Face Hub and Docker Hub, under their own licences; nothing of them is redistributed.
  For its Modal environment and its ProgramBench runs, its lockfile adds SWE-ReX 1.4.0 (MIT),
  Modal's client 1.7.1 (Apache-2.0) and ProgramBench 1.2.5 (Meta Platforms, MIT, with its
  instances), and what they need, all under open-source licences (MIT, Apache-2.0, BSD, ISC;
  bashlex GPL-3.0-or-later), each installed unmodified from PyPI.
- **pr-agent** v0.50.0, in `catalog_upstream/pr-agent/`. Copyright (c) 2026 The PR Agent. MIT
  License (its LICENSE was AGPL-3.0 until 2026-05-20 and Apache-2.0 until 2026-07-09; MIT at
  this release); the full text is in [`catalog_upstream/pr-agent/LICENSE`](catalog_upstream/pr-agent/LICENSE).
  Source: https://github.com/The-PR-Agent/pr-agent at
  e673a02076ce09a4726c3d0c3cc85780e59ca52b. Its 123 locked dependencies (its own lock,
  with its github and bitbucket extras and its similar-issue group) are all under open-source
  licences (MIT, Apache-2.0, BSD, ISC, MPL-2.0, PSF-2.0; html2text GPL-3.0-or-later; PyGithub
  LGPL-3.0),
  LiteLLM among them (MIT; no folder named enterprise/ is installed).
- **OpenHands** software-agent SDK v1.62.0 (openhands-sdk and openhands-tools), in
  `catalog_upstream/openhands/`. Copyright (c) 2026 OpenHands contributors. MIT License; the full text
  is in [`catalog_upstream/openhands/LICENSE`](catalog_upstream/openhands/LICENSE). Source:
  https://github.com/OpenHands/software-agent-sdk at
  504a88cab0fb48ee5226238ad7b8f1d865fa84a8. Its agent server (openhands-agent-server 1.62.0, of
  the same repository, release and licence) is downloaded unmodified at install by its wheel's
  sha256. Its locked dependencies are all under open-source licences; func-timeout (LGPL-2.1, for
  its browser tool) is installed from its own source archive, by its sha256, and
  lmnr-claude-code-proxy (a proprietary module Laminar loads only beside the Claude Agent SDK) is
  left out.
- **OpenHands/extensions** (its public skills), commit 87bd17d7fdcfc25917a38dc055ea0d4837effd55:
  MIT, Copyright (c) 2025 OpenHands. Downloaded unmodified at install by its source archive's
  sha256 into the OpenHands entry's installation, read only when a task asks for its public
  skills.
- **goose** v1.59.1, the project's own release builds (downloaded at install, each checked by
  the sha256 GitHub records), with its source at
  e62a656f460d6399b34c747014d810727ff70b05 in `catalog_upstream/goose/`. Copyright Block, Inc. and the
  goose contributors. Apache License 2.0; the full text is in
  [`catalog_upstream/goose/LICENSE`](catalog_upstream/goose/LICENSE). Every crate its Cargo.lock names was
  checked at crates.io to be under an open-source licence
  (`adapters/goose_adapter/crate-licences.jsonl`).
- **jcode** v1.11.7, the project's own release builds (downloaded at install, each checked by the
  sha256 in the release's SHA256SUMS), with the parts of its source that say how it works at
  632b29e76cfe615b0e34253b025a10447ad241c3 in `catalog_upstream/jcode/`. Copyright (c) 2025 Jeremy
  Huang. MIT License; the full text is in
  [`catalog_upstream/jcode/LICENSE`](catalog_upstream/jcode/LICENSE). Every crate its Cargo.lock names
  declares an open-source licence in its own manifest (`adapters/jcode_adapter/crate-licences.jsonl`).
- **Browser Agent Bridge** v0.10.1 (1jehuang/firefox-agent-bridge, commit
  b8b0c146bae4e547b227cca3862df511b43ceabe): its extension's scripts, downloaded at install for
  jcode's browser tool, each checked by its sha256. Licensed under the MIT License; its LICENSE is
  installed beside them.
- **For a jcode run on jcode itself**, each fetched the first time one needs it and checked by its
  sha256: jcode's own source at the same commit (MIT, its LICENSE inside), Rust 1.99.1 with rustfmt
  and clippy (MIT OR Apache-2.0, its notices inside), and the crates its Cargo.lock names, by Cargo.
- **Hermes Agent** v0.23.3, in `catalog_upstream/hermes-agent/` (everything but its tests, its
  desktop app, its website and its contributors' list). Copyright (c) 2025 Nous Research. MIT
  License; the full text is in
  [`catalog_upstream/hermes-agent/LICENSE`](catalog_upstream/hermes-agent/LICENSE). Source:
  https://github.com/NousResearch/hermes-agent at caafe5389ae585ef77387a962aee05b1bcf17029. Its
  114 locked dependencies (with its mcp, anthropic, edge-tts, messaging, fal and acp extras;
  agent-client-protocol 0.9.0, Apache-2.0) are all
  under open-source licences (MIT, Apache-2.0, BSD, ISC, MPL-2.0, PSF-2.0, MIT-CMU; edge-tts and
  python-telegram-bot LGPL-3.0), NVIDIA's NeMo Relay (Apache-2.0) among them; left out is psutil
  built from a git commit for Android only. Its apps/shared and apps/desktop workspace packages
  (same MIT licence) are downloaded when it is installed, from GitHub's archive of its pinned
  commit, by sha256. The first time its dashboard or Webapp runs, it builds their pages with its
  own package manager's Node 26.12.1 and pnpm 12.15.0, each by the sha256 in its pm/lock.json,
  from the npm packages its pnpm-lock.yaml pins, under open-source licences except gsap 3.15.0,
  under GreenSock's Standard "no charge" license (https://gsap.com/standard-license); none is
  redistributed. Its environment is built on python-build-standalone's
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
https://registry.npmjs.org/three/-/three-0.184.0.tgz (its integrity and sha256 are pinned in
`PINS.json`), each pinned by sha256 in `PINS.json` beside them and checked before it is served.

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
| Python packages in `requirements.lock` (106) | pinned there | PyPI | each package's own, in `.venv/lib/python3.12/site-packages/*.dist-info/` |
| uv | `config/toolchains.yaml` | github.com/astral-sh/uv releases | Apache-2.0 or MIT |
| Python 3.12 (when the computer has none) | chosen by uv | python-build-standalone, through uv | Python Software Foundation License, with the licences of its bundled components (`lib/python3.12/LICENSE.txt`) |
| Rust (when the computer has none, or one too old to build Haskap's native parts) | `rust` in `config/toolchains.yaml` | static.rust-lang.org | MIT or Apache-2.0, with the licences of its bundled components (`share/doc/` in its folder) |
| Node.js | `config/toolchains.yaml` | nodejs.org | MIT, with the licences of its bundled components (`LICENSE` in its folder) |
| Codex | `config/toolchains.yaml` | npm, `@openai/codex` | Apache-2.0 |
| Kimi Code CLI | `config/toolchains.yaml` | npm, `@moonshot-ai/kimi-code` and the dependencies in `config/kimi-code/package-lock.json` | MIT; its dependencies, each its own |
| Claude Code | `config/toolchains.yaml` | npm, `@anthropic-ai/claude-code-linux-x64` (x86-64) or `@anthropic-ai/claude-code-linux-arm64` (ARM64); on a Mac `@anthropic-ai/claude-code-darwin-arm64` or `-darwin-x64` | Anthropic's own licence (`LICENSE.md` in the package); not open source |
| GitHub Copilot CLI | `config/toolchains.yaml` | npm, `@github/copilot-linux-x64` (x86-64) or `@github/copilot-linux-arm64` (ARM64); its binary checked against GitHub's release of the same version | GitHub's own "GitHub Copilot CLI License" (`LICENSE.md` in the package): install and run copies, no modification; not open source |
| pnpm | `config/toolchains.yaml` | npm, `pnpm` | MIT |
| Google Chrome | current stable | Google's apt repository | Google's terms of service |
| Caddy (only when the HTTPS gateway is turned on) | `caddy:2` image | Docker Hub | Apache-2.0 |
| The document readers | `config/documents/readers.txt` and `config/licences.yaml` | PyPI wheels: see [The document readers](#the-document-readers) | the declared upstream-component policy: see below |
| git (only where the computer's git is older than 2.45.1) | `config/toolchains.yaml` | kernel.org source tarball, built here | GPL-2.0: see below |
| ttyd (Linux, only when an entry's own terminal is first opened) | `config/toolchains.yaml` | github.com/tsl0922/ttyd releases (its static builds) | MIT, with libwebsockets, libuv and json-c, each MIT |
| MinGit (Windows, only where the PC has no Git for Windows 2.45.1 or later) | `config/toolchains.yaml` | github.com/git-for-windows/git releases | GPL-2.0, with the licences of its bundled components (`LICENSE.txt` in its folder): see below |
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

jcode's talk key and icon (off unless the owner turns them on) speak to a Linux desktop's own
message bus with **jeepney** 0.9.0 (https://gitlab.com/takluyver/jeepney; Copyright (c) 2017 Thomas
Kluyver; MIT, the text in its `jeepney-0.9.0.dist-info/licenses/LICENSE`), pure Python. It is
pinned in `requirements.lock` by hash and installed from PyPI on Linux, not redistributed.

Crews (`harness/crews/`, off unless the owner turns it on) connects trusted people's Haskaps
with **iroh** 1.2.0, the Python binding of Iroh (https://github.com/n0-computer/iroh-ffi and
https://github.com/n0-computer/iroh; Copyright 2025 N0, INC.; MIT OR Apache-2.0, the texts in
its `iroh-1.2.0.dist-info/licenses/`). It is pinned in `requirements.lock` by hash and installed
from PyPI as a wheel for Linux x86-64 and ARM64 (glibc 2.28 or later), macOS on Apple silicon and
Windows x64, not redistributed; elsewhere it is not installed and Crews says it cannot run. The
453 Rust crates compiled into it are listed with their licences in the wheel's
`sboms/iroh-ffi.cyclonedx.json`: MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, Zlib,
Unlicense, CC0-1.0, BSL-1.0 and Unicode-3.0 (or a choice among them), CDLA-Permissive-2.0 (the
root certificates of webpki-roots and webpki-root-certs) and MPL-2.0 (attohttpc and Mozilla's
uniffi crates, whose source is at https://github.com/algesten/attohttpc and
https://github.com/mozilla/uniffi-rs). When Crews is on, Iroh may reach n0's public relays and
address lookup (relay and DNS servers n0 runs); they carry only end-to-end encrypted traffic.

A run of Codex CLI's extracted agent copies three pure-Python packages from
`requirements.lock` into that run's folder, unchanged: Jinja2 and MarkupSafe
(BSD-3-Clause) and PyYAML (MIT). Their licences are in their `*.dist-info/`
folders, as above.

git is GPL-2.0. Haskap uses it only as a separate program that it starts. Where
the computer's git is too old, `./setup.sh` builds git from the unchanged
upstream source on that computer, into its own folder under the toolchains
folder. On Windows, where the PC has no Git for Windows that recent, setup and the
Windows app download Git for Windows' MinGit (https://github.com/git-for-windows/git;
the Git for Windows project) unchanged from its release instead, checked against its
pinned sha256, into its own folder under the toolchains folder; its `LICENSE.txt` there
carries git's licence and those of the components it bundles. git is not in this
repository, the release archive or the desktop packages.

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

On a Mac, the Haskap app installs uv, Node.js, Codex and Claude Code from
their macOS builds (`darwin-arm64` or `darwin-x64` in `config/toolchains.yaml`),
under the same licences as above. Codex's macOS package also carries its own
voice-runtime libraries (GStreamer, GLib, libffi, Opus, PCRE2, zlib and
proxy-libintl) with their licence texts in
`package/vendor/<target>/codex-resources/voice/licenses/` (LGPL-2.1 for the
GStreamer and GLib libraries, which are separate dynamically loaded files).
On a Mac, Google Chrome is installed from Google's signed, notarized disk image
(see `browser:` in `config/toolchains.yaml`; Google's terms of service apply).

## Compiled into Haskap's native library

`haskap_native`, the part of Haskap's backend written in Rust (`harness/platform/shared/native/`),
is built by `./setup.sh`, and comes built in the desktop app. The crates its `Cargo.lock` names,
from crates.io and each checked against the checksum recorded there, are compiled into it or used
to build it, unmodified, with Rust's own standard library (MIT or Apache-2.0). Their versions,
licences and full licence texts are in
[`harness/platform/shared/native/CRATE-LICENCES.txt`](harness/platform/shared/native/CRATE-LICENCES.txt).

## Bundled in the Haskap Mac app

The Electron Mac app (`desktop/electron`, built on macOS) carries its own
Python, so it needs no Homebrew or system Python. These are inside
`Haskap.app/Contents/Resources/runtime/`, listed with every file's sha256 in
`RUNTIME-MANIFEST.json` there. Nothing in them is modified.

| Component | Version | Source | Licence |
|---|---|---|---|
| CPython, as python-build-standalone's relocatable `install_only_stripped` build | `python_runtime` in `config/toolchains.yaml` (3.12.16, release 20261026) | github.com/astral-sh/python-build-standalone releases, checked against the release's `SHA256SUMS` | Python Software Foundation License 2.0 (`python/lib/python3.12/LICENSE.txt`). The build statically links third-party libraries (OpenSSL, SQLite, XZ, zlib, bzip2, libffi, Tcl/Tk and others), each under its own licence; python-build-standalone lists them in the `PYTHON.json` of its full release archives (not in the `install_only` archive). A release build should copy those texts into the app; this development build does not yet |
| Python packages in `requirements.lock` (106) | pinned there | PyPI, each checked against its hash by the pinned uv | each package's own, in `python/lib/python3.12/site-packages/*.dist-info/`; the non-permissive ones are listed above |

The uv that installs the packages is used at build time only and is not in the
app. Electron and its Chromium are under their own licences, which
electron-builder places in the app's `Contents/Resources` (`LICENSE.electron.txt`,
`LICENSES.chromium.html`).

## The document readers

`./setup.sh` installs the readers that the Documents tools use for PDF and
Excel files, as part of every installation, into their own folder under the
toolchains folder (never `.venv`). They are pure Python wheels, each checked
against the sha256 that `config/documents/readers.txt` pins, installed without
other dependencies. They are not in this repository or the release archive.
`harness/documents/install.py` checks the installed folder with Haskap's licence
scan and also refuses any compiled library; nothing is installed when it finds one.

`config/licences.yaml` declares the installation policy. Permissive licences
are allowed freely. Weak copyleft, OFL fonts and named runtime exceptions are
allowed for unmodified upstream components used as separate programs or
dynamically linked libraries. Plain GPL/AGPL and unknown licences are blocked
with the exact item named. This is Haskap's installation policy, not legal advice.

| Component | Version | Source | Licence |
|---|---|---|---|
| pypdf (PDF text) | 7.1.1 (the version `requirements.lock` pins) | PyPI wheel | BSD-3-Clause |
| openpyxl (Excel workbooks) | 3.1.5 | PyPI wheel | MIT |
| et-xmlfile (used by openpyxl) | 2.0.0 | PyPI wheel | MIT; it holds code from the Python standard library under the Python Software Foundation License, whose text it includes |

Word (.docx), OpenDocument (.ods) and CSV files, the SQL queries and the
charts use only the Python standard library (`sqlite3` with SQLite, which is
in the public domain) and Haskap's own code. The charts' PNG text is drawn
with Haskap's own stroke font; no font file is used.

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
* eSpeak NG 1.52.0 (GPL-3.0-or-later, github.com/espeak-ng/espeak-ng), the libespeak-ng and
  espeak-ng-data that espeakng-loader 0.2.4's wheel carries (from PyPI, by its sha256), with
  eSpeak NG's COPYING kept beside it. It gives the phonemes of Spanish, French, Italian,
  Brazilian Portuguese and Hindi sentences, which Kokoro then says. It is a separate program:
  only `harness/voice/espeak_phonemizer.py` (GPL-3.0-or-later) loads it, in its own confined
  process; Haskap sends it lines of text and reads its phonemes back.
* Japanese's reader as Kokoro's own pipeline calls it: hexgrad/misaki 0.9.4's cutlet reader
  (misaki/cutlet.py, num2kana.py and data/ja_words.txt; Apache-2.0), with fugashi 1.5.2 (MIT
  and BSD-3-Clause; its wheel carries MeCab, BSD-3-Clause of its three licences), jaconv 0.5.0
  (MIT) and UniDic lite 1.0.8 (its package MIT; UniDic 2.1.2, BSD-3-Clause of its three
  licences), each from PyPI by its sha256, unmodified, in a folder of its own.
* Supertonic 3 (Supertone Inc.), German and Korean, as exported to ONNX with int8 weights by
  k2-fsa (sherpa-onnx-supertonic-3-tts-int8-2026-05-11.tar.bz2, release tts-models, by its
  sha256). Its model is under the BigScience Open RAIL-M License
  (huggingface.co/Supertone/supertonic-3, LICENSE at 3cadd1ee), whose Attachment A restricts how
  it may be used; Supertone's sample code is MIT. It is not installed with the other voices:
  it is downloaded only once the person has read that licence in Settings, Voice and accepted
  it (the record keeps who, when and the sha256 of the text), and the licence's text is kept
  beside the model.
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

## The map of your machines (installed with every size)

The map in Settings, Machines draws the person's machines with Homelab Diagram's own published web build,
unmodified, pinned by its size and sha256 (`config/toolchains.yaml`, machine_map) and installed
into the toolchains; it is not in this repository or the release archive.

* **Homelab Diagram** v0.6.1 (MIT, Copyright (c) 2026 Goblinmine),
  https://github.com/Goblinmine/homelab-diagram; its source (`src`, `schema`, `scripts`,
  `examples`, README, LICENSE and its build files) is pinned, unmodified, in
  `system_upstream/homelab-diagram` at commit 7cff34280dcec48893fc56ae14effa7050994938 (the
  v0.6.1 tag); the repository keeps its record. Its build carries .NET 11 (MIT, .NET Foundation
  and Contributors), YamlDotNet (MIT) and the Fira Sans and Fira Code fonts (SIL OFL-1.1), with
  its LICENSE and the fonts' texts kept beside them. The same project is also a catalog entry,
  below.

## Machines (installed on request)

`./setup.sh install incus` and `./setup.sh install ansible` install the two programs that place
a run's steps on another computer ([Machines](docs/guides/machines.md)). Each is run as a separate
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

The Mac app sets its Linux VM up only when the person asks ([Machines](docs/guides/machines.md#this-macs-linux-vm)).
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
Haskap's licence policy (`config/licences.yaml`) before it is downloaded.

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
  redistributed, with wandb 0.31.0 (MIT) for its W&B logging, which is off unless the person
  connects their own account; it fetches no price table.
* **promptfoo** 0.125.1 (https://github.com/promptfoo/promptfoo, commit
  8569e72ed6cf7737082a6042be8d925e40f9739d). Copyright Ian Webster and the promptfoo
  contributors. MIT. Its agent mode gives the same promptfoo's MCP server (`promptfoo mcp`) to a
  host agent, from the same packages. Run unmodified from its npm release with the 773 packages
  `adapters/promptfoo_adapter/package-lock.json` pins (among them libsql's Linux build, MIT,
  esbuild's, MIT, and the optional packages its providers load: @huggingface/transformers
  4.3.1, Apache-2.0, with @huggingface/tokenizers, Apache-2.0, @huggingface/jinja, MIT, and
  onnxruntime-node 1.30.0 and onnxruntime-web, MIT; playwright and playwright-core 1.64.1,
  Apache-2.0; playwright-extra 4.3.6 and puppeteer-extra-plugin-stealth 2.11.2, MIT;
  @openai/agents 0.14.3, MIT; @openai/codex-sdk and @openai/codex 0.156.1, Apache-2.0; and
  @anthropic-ai/claude-agent-sdk 0.3.296 with the Claude Code build it ships, under
  Anthropic's own terms (its LICENSE.md: https://code.claude.com/docs/en/legal-and-compliance),
  not open source). Chrome Headless Shell 156.0.8078.4 (BSD-3-Clause and its components'
  licences), from Playwright's CDN, by sha256. Its scan-model's ModelAudit 0.2.54 (MIT,
  https://github.com/promptfoo/modelaudit) and the 102 wheels `modelaudit.lock` pins (each
  under its own free licence: numpy, scipy and scikit-learn BSD-3-Clause, h5py BSD-3-Clause,
  onnx Apache-2.0, safetensors Apache-2.0, protobuf BSD-3-Clause, pydantic MIT, py7zr
  LGPL-2.1-or-later, among them), on python-build-standalone's CPython 3.11.18 (PSF-2.0 and its
  components' licences), fetched when a run first scans. Installed from the npm registry,
  PyPI and GitHub releases, not redistributed. Its telemetry, update check, sharing and
  remote generation are off by its own settings (ModelAudit's telemetry by the same switch).
* **GPT Researcher MCP** (gptr-mcp) v0.0.1 (https://github.com/assafelovic/gptr-mcp, commit
  e8ba77d530c468b62af072e9a631ec83aa83ccd3). Copyright (c) 2025 Assaf Elovic. MIT. Kept
  unmodified in catalog_upstream/gptr-mcp and run on the 198 wheels
  `adapters/gptr_mcp_adapter/requirements.lock` pins (gpt-researcher 0.17.0 among them: its
  LICENSE is Apache-2.0, its metadata says MIT; and PyMuPDF, AGPL-3.0, as for GPT Researcher
  above), with sgmllib3k, langdetect and docopt from their PyPI sources (plain Python, unmodified); installed from
  PyPI by hash, not redistributed.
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
  not ("contrib"). Its paper's pdflatex, bibtex and latexmk come from TinyTeX v2026.11
  (rstudio/tinytex-releases; TeX Live under its free licences, mostly LPPL, GPL and public
  domain), downloaded unmodified at install.

**GPT Researcher**

* Source: https://github.com/assafelovic/gpt-researcher, commit
  0957c301ed06c2a5857b834358c7227c739041d4 (v3.7.0).
* Copyright Assaf Elovic and contributors.
* Licence: Apache License 2.0 (LICENSE). The project's package metadata says MIT, but its
  LICENSE file is Apache-2.0.
* Kept unmodified in catalog_upstream/gpt-researcher.
* What a coding agent tests its own copy of it with (`adapters/gpt_researcher_adapter/envs/dev.lock`,
  from PyPI by hash, in a layer of its own): pytest 9.2.0, pluggy, iniconfig, pytest-timeout and
  pytest-forked (MIT), pytest-asyncio (Apache-2.0), and ddgs 9.16.1 (MIT), its DuckDuckGo search.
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

**PaperQA (paper-qa, paper-qa-pypdf, paper-qa-pymupdf, paper-qa-docling, paper-qa-nemotron)**

* Source: https://github.com/Future-House/paper-qa, commit
  57e89f7223b0960d5ee5ea048c69e3c47e088572 (v2026.08.12).
* Copyright FutureHouse.
* Licence: Apache License 2.0 (LICENSE).
* Kept unmodified in catalog_upstream/paper-qa, and installed from the project's release wheels of that
  commit. paper-qa-pymupdf is AGPL-3.0; the other readers are Apache-2.0.
* Dependencies of its readers: PyMuPDF 1.27.2.2 (Artifex, AGPL-3.0, an unmodified library);
  pdfplumber 0.11.9 and pdfminer.six (MIT); Docling 2.80.0, docling-core, docling-parse and
  docling-ibm-models (IBM, MIT); PyTorch 2.10.0 (CPU build) and torchvision 0.25.0
  (BSD-3-Clause); RapidOCR 3.7.0 and its PP-OCRv4 models (Apache-2.0); docling-layout-heron
  (Apache-2.0); TableFormer from docling-models (CDLA-Permissive-2.0); aiobotocore and
  botocore (Apache-2.0); antlr4-python3-runtime 4.9.3 (BSD-3-Clause).
* Its local, qdrant and zotero extras: sentence-transformers 5.3.0 (Apache-2.0), scikit-learn
  1.8.0 and threadpoolctl 3.6.0 (BSD-3-Clause); the model sentence-transformers/all-MiniLM-L6-v2
  at 1110a243 (Apache-2.0), fetched from huggingface.co when asked; qdrant-client 1.17.1
  (Apache-2.0), grpcio 1.78.0 (Apache-2.0), protobuf 7.34.0 (BSD-3-Clause), h2, hpack and
  hyperframe (MIT), portalocker 3.2.0 (BSD-3-Clause); pyzotero 1.11.0 (BlueOak-1.0.0),
  feedparser 6.0.12 (BSD-2-Clause), sgmllib3k 1.0.0 (BSD), bibtexparser 1.4.4 (LGPL-3.0 or
  BSD, an unmodified library built from its PyPI source), pyparsing 3.3.2 (MIT), whenever
  0.9.5 (MIT).
  Also sentence-transformers' all-MiniLM-L12-v2 (a50ef001), all-mpnet-base-v2 (e8c3b32e),
  all-distilroberta-v1 (842eaed4), paraphrase-multilingual-MiniLM-L12-v2 (e8f8c211) and
  paraphrase-multilingual-mpnet-base-v2 (4328cf26), each Apache-2.0, fetched from
  huggingface.co when asked.

**BambooAI**

* Source: https://github.com/pgalko/BambooAI, commit
  2153bf8bf86d73afc264468aa2e7a329b60f0a70 (v2.7.4).
* Copyright (c) 2023-2026 Palo Galko. Licence: MIT (LICENSE).
* Kept unmodified in catalog_upstream/bambooai (its library, analyst and kernel; its web app and
  deployment files are not imported).
* Run on the 148 wheels `adapters/bambooai_adapter/requirements.lock` pins, installed from PyPI by
  hash and not redistributed, each under its own licence: among them pandas, numpy, scipy,
  scikit-learn, statsmodels, seaborn and IPython (BSD-3-Clause), matplotlib (its PSF-style
  licence), Plotly 5.24.1 (MIT), kaleido 0.2.1 (MIT, bundling a Chromium build under its BSD
  and third-party licences), pyarrow (Apache-2.0), openai (Apache-2.0), tiktoken (MIT), and for
  its Anthropic client anthropic 2.8.0 (MIT), docstring-parser 0.18.0 (MIT) and
  opentelemetry-api 1.45.2 (Apache-2.0); and on the four packages published only as source that
  `adapters/bambooai_adapter/source-builds.txt` pins, among them fitparse 1.2.0 (MIT).

**crewAI 1.15.45 (crewai, crewai-core, crewai-cli, crewai-files, crewai-tools)**

* Source: https://github.com/crewAIInc/crewAI, commit
  29311aeb08c5ec0079d95d1fad05f3b227518f52 (1.15.45).
* Copyright (c) 2025 crewAI, Inc. Licence: MIT (LICENSE).
* Kept unmodified in catalog_upstream/crewai (its four packages' sources, licence, README,
  pyproject files and uv.lock; its tests, docs and other packages, crewai-files among them, are
  not imported), and installed from the project's own release wheels of that commit, which are that source byte for
  byte.
* Run on the 138 wheels `adapters/crewai_adapter/requirements.lock` pins (its own uv.lock's
  versions), installed from PyPI by hash and not redistributed, each under its own licence (all
  open source): among them lancedb, pyarrow, qdrant-client, openai, tokenizers, requests and
  tenacity (Apache-2.0), pydantic, instructor, mcp, rich, textual, tinytag, python-magic,
  python-calamine, tiktoken and pdfplumber (MIT), numpy, pandas, pypdf, aiocache, PyAV (whose
  wheels hold FFmpeg with x264 and x265, GPL), lxml and click (BSD), certifi (MPL-2.0) and pytube (Unlicense).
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
  pyproject.toml; its examples, tests, static images and Docker files are not imported). Its
  agent mode gives the same pinned browser-use's MCP server (`browser-use --cli-mcp`), its
  browser-use skill and its CLI to a host agent, on the same wheels.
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
  (github.com/google/osv-scanner, commit bfe2f84abd2f09fe0b83ba7f6dad40d296762f40). Its agent
  mode runs the same release binary as its own MCP server (`osv-scanner experimental-mcp`,
  cmd/osv-scanner/mcp) for a host agent. It queries
  osv.dev at run time; no vulnerability data is pinned or redistributed. Its Go call analysis
  uses **Go** 1.27.4 (The Go Authors, BSD-3-Clause), the Go project's own Linux build from
  go.dev/dl, downloaded at install and checked by sha256, not redistributed. Its Rust call
  analysis uses **Rust** 1.100.0 (rustc, cargo and the standard library; The Rust Project
  Developers, MIT OR Apache-2.0, with the third-party licences its own LICENSE-THIRD-PARTY and
  COPYRIGHT name), the Rust project's own Linux builds from static.rust-lang.org, fetched the
  first time a run asks and checked by sha256, not redistributed.
* **Syft** 1.57.2. Copyright (c) Anchore, Inc. Apache-2.0. The release binary is downloaded
  from github.com/anchore/syft at install, not redistributed; its source is in
  catalog_upstream/syft (commit 1a72047fd46c72e0a12ee77e24b23d2316753d08, the v1.57.2 tag).
  Its attest runs **cosign** 3.1.4 (Copyright The Sigstore Authors, Apache-2.0): its release
  binary for Linux, macOS or Windows (cosign-windows-amd64.exe, also on Windows on Arm)
  downloaded from github.com/sigstore/cosign by sha256 the first time Syft's attest runs, not
  redistributed.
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
  not redistributed. It uploads only when the task asks; with @lhci/server 0.16.1
  (Apache-2.0) and sqlite3 6.0.1 (BSD-3-Clause; SQLite public domain), its prebuilt N-API
  binary from github.com/TryGhost/node-sqlite3 v6.0.1, and the 441 packages its lockfile now
  pins (sequelize 6.37.8 MIT and others: MIT, ISC, Apache-2.0, BSD, BlueOak-1.0.0, 0BSD).
  Lighthouse CI's source
  is in catalog_upstream/lighthouse-ci (github.com/GoogleChrome/lighthouse-ci, commit
  b0c42f47e6abef0801e90e7ef54e2b22c4c1443f).
* Both draw in **Chrome Headless Shell** 156.0.8078.4 and run on **Node** 24.21.0, the same
  pinned builds as the mermaid-cli entry's (see that entry).
* **adapters/opengrep_adapter/rules/haskap-security.yaml** is Haskap's own (Apache-2.0). No
  Semgrep or opengrep community rules are included; opengrep-rules (below) fetches them at
  install, once its licence is accepted.
* **Bandit** 1.9.4. PyCQA and the Bandit contributors. Apache-2.0, run unmodified from its
  source in catalog_upstream/bandit (commit 92ae8b82fb422a639f0ed8d99e96cea769594e08), with the 15
  wheels `adapters/bandit_adapter/requirements.lock` pins (its sarif extra's sarif-om and
  jschema-to-python, MIT; its baseline extra's GitPython, gitdb and smmap, BSD-3-Clause;
  stevedore, pbr and PyYAML; rich; all MIT, BSD or Apache-2.0).
* **markdownlint-cli2** 0.24.1 with **markdownlint-cli2-formatter-sarif** 0.0.5. Copyright
  David Anson. MIT, run unmodified from their npm releases (source in
  catalog_upstream/markdownlint-cli2, commit c01a1853c19b175aee6a09f24e2ad9b748c485ad) with the 89
  packages `adapters/markdownlint_cli2_adapter/package-lock.json` pins (markdownlint and
  markdown-it MIT; the rest MIT, ISC, BSD-2-Clause, BSD-3-Clause, and argparse PSF-2.0).
  Installed from the npm registry, not redistributed. It runs on the same pinned Node. With
  npm 11.20.0 (Artistic-2.0; its bundled packages ISC, MIT, BlueOak-1.0.0, Apache-2.0,
  BSD-2-Clause, BSD-3-Clause, CC0-1.0, and spdx-exceptions' data CC-BY-3.0), its registry
  tarball checked by sha256, run unmodified to install the custom rules a project names; not
  redistributed.
* **Vale** 3.27.0. Copyright Joseph Kato and the Vale contributors. MIT. Its project's own
  release builds, downloaded at install and checked by sha256, not redistributed; its source
  is in catalog_upstream/vale (commit 4ce91ef208b37f9ac2894766e8cd7b33ffe3baed). The 57 Go modules
  its build links (read from the binary's build record) are MIT, BSD-2-Clause, BSD-3-Clause
  or Apache-2.0. Its **Microsoft style** (vale-cli/Microsoft v0.15.2, commit 6ea641c1,
  Copyright (c) 2018-2019 Joseph Kato, MIT) is downloaded from its release at install, with
  its licence, as are its **Google** (v0.7.2, MIT), **write-good** (v0.4.1, MIT),
  **proselint** (v0.3.4, BSD-3-Clause), **Readability** (v0.2.0, MIT) and **alex** (v0.2.3,
  MIT) styles (vale-cli, Joseph Kato), each with its licence file from the same commit.
  Vale reads other formats through programs downloaded at install, each checked by sha256,
  run unmodified and not redistributed: **Docutils** 0.23 (David Goodger and the Docutils
  contributors; public domain, a few files BSD-2-Clause, BSD-3-Clause or 0BSD), its wheel from
  PyPI; **Asciidoctor** 2.0.26 (Copyright (C) 2012-present Dan Allen, Sarah White, Ryan
  Waldron, and the individual contributors to Asciidoctor; MIT), with its licence; **Ruby**
  3.4.6, Homebrew's portable build (Ruby licence or BSD-2-Clause); the **DITA Open Toolkit**
  4.4.2 (the DITA-OT project; Apache-2.0), with its LICENSE and NOTICES.txt; **Eclipse
  Temurin** 25.0.5.1+2 Java runtime (Eclipse Adoptium; GPL-2.0 with the Classpath Exception);
  on Linux **xsltproc**, **libxslt** 1.1.45 and **libxml2** 2.15.4 (Daniel Veillard and the
  libxml2/libxslt contributors; MIT) with the libraries they load, conda-forge's packages (listed
  under "conda-forge's packages"); on Linux **typst2vast** 0.2.0 (Joseph Kato; MIT per its Cargo.toml, its repository holding no
  licence file), built at install from its crate and 48 crates (typst-syntax, typst-utils and
  typst-timing 0.13.1 Apache-2.0; the rest MIT, MIT OR Apache-2.0, Unlicense OR MIT, or with
  Unicode-3.0), with Rust 1.99.1, which is removed once it is built; and Vale's own
  **tree-sitter grammars** from its v3.27.0 release (built from the go-tree-sitter bindings'
  grammar sources, MIT).
* **GuardDog** 3.2.0. Copyright Datadog, Inc. Apache-2.0; its NOTICE and third-party list are
  kept in catalog_upstream/guarddog (commit 3da172679cb58b1c9a780f9f5d640f855be016dc), from which it
  runs unmodified. Its YARA rules are its own. Its 38 locked wheels are open source; among
  them pytest 9.2.0 (MIT, for testing a rule the person has written), pygit2 (GPL-2.0 with the linking exception; its wheel bundles libgit2, under the same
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
  Its browse terminal on Windows: ttyd 1.7.7 (Shuanglei Tao, MIT,
  https://github.com/tsl0922/ttyd; its static build, with libwebsockets, libuv and json-c, MIT),
  downloaded unmodified from its GitHub release at install.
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
  registry with install scripts off, not redistributed. With GitHub CLI 2.105.0 (MIT),
  GitHub's release builds checked by sha256, run unmodified; not redistributed.
  With SonarQube CLI 1.13.1.18209 (https://github.com/SonarSource/sonarqube-cli, LGPL-3.0;
  Copyright SonarSource Sàrl), SonarSource's builds from binaries.sonarsource.com checked by
  sha256 and their signatures, run unmodified with its telemetry off; not redistributed.
* **Strix** v1.7.1 (https://github.com/usestrix/strix, commit
  685bbc8138d35fc9fe378ac37ec0d9198b9c46a3). Copyright 2025 OmniSecure Inc. Apache-2.0
  (LICENSE); the project ships no NOTICE file. Kept unmodified in catalog_upstream/strix and run
  from there, on the 89 wheels `adapters/strix_adapter/requirements.lock` pins (among them the
  OpenAI Agents SDK 0.19.4, openai 2.54.0, LiteLLM 1.109.1, docker 7.2.0 and Caido's
  caido-sdk-client 0.3.2), installed from PyPI by hash, not redistributed, each under its own
  licence. The containers it starts run Strix's own image, `ghcr.io/usestrix/strix-sandbox`
  1.4.1, pulled by its index digest
  (sha256:c8e70302ba4a69b678b4001c909b134d8d0b84625d7b23feed59ece02672c1d2, its linux/amd64 and
  linux/arm64 builds) and never changed: a Kali Linux base with nmap, nuclei, opengrep, sqlmap
  and other tools, each under its own licence; not redistributed by Haskap. Its telemetry is
  off. Its terminal interface's program, strix/bin/strix-tui, is the project's own build from
  its v1.7.1 release wheels (Apache-2.0), checked by sha256 and run unmodified, not
  redistributed; it is statically linked with Go modules under their own licences
  (Charmbracelet's Bubble Tea, Bubbles, Lip Gloss and others, MIT; golang.org/x/sys and x/text,
  BSD-3-Clause).
* **ARTEX** v0.7.1 (https://github.com/BaaRai/ARTEX, commit
  6479ed70f339057118e32b93df238850eed658b7, the v0.7.1 tag). AGPL-3.0 (LICENSE); a community
  continuation of Autumn-27/ARTEX. Kept unmodified in catalog_upstream/artex and run from there.
  ARTEX's own images are pulled on the machine's Docker by their image-index digest and never
  changed, each AGPL-3.0, not redistributed by Haskap: `ghcr.io/baarai/artex` (the panel, with its
  Next.js UI embedded), `ghcr.io/baarai/artex-runner`, `ghcr.io/baarai/artex-worker` and
  `ghcr.io/baarai/artex-egress-proxy`, all v0.7.1. Its database is PostgreSQL 16-alpine
  (`docker.io/library/postgres`, the PostgreSQL License), pulled by its digest and never changed,
  not redistributed. ARTEX's optional Ghidra reverse-engineering sidecar
  (`docker.io/biniamfd/ghidra-headless-rest` 1.2.1) is used only by the `test-binaries` entry
  point, pinned and pulled by its digest (linux/amd64) and never changed, not redistributed. The
  image bundles the NSA's Ghidra framework (Apache-2.0); the thin REST wrapper around it, a
  single-maintainer project (github.com/biniamf/ai-reverse-engineering), states no licence of its
  own, so only its Ghidra payload is covered. Haskap neither bundles nor redistributes the image: it
  is pulled to run on the person's own machine, reproducing ARTEX's own default overlay, which pins
  the same digest. The adapter's launcher (haskap_artex) is Haskap's own and
  uses the standard library only (`adapters/artex_adapter/requirements.lock` pins nothing). ARTEX's
  telemetry and update check are off.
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
* **GitHub Copilot CLI** v1.0.119 (GitHub, Inc.). **Non-free, not part of Haskap.** The GitHub
  Copilot CLI License (LicenseRef-GitHub-Copilot-CLI): install and run copies as published,
  redistribute unmodified only as part of an application that does more than it; no
  modification. Its record, `nonfree_upstream/copilot-cli`, keeps GitHub's github/copilot-cli
  repository at commit f2d66f78770fa7f3a2f769dc533c74ecc97e06a5 (the v1.0.119 tag): its
  LICENSE.md (word for word), README, changelog, install script and container files, no
  program. The program is Haskap's pinned toolchain of it (`config/toolchains.yaml` copilot:
  GitHub's npm package for this computer, its binary checked against GitHub's release),
  downloaded from its publisher, never carried.

* Marketing Skills (coreyhaines31/marketingskills, commit
  1f837447b20bb6f0e72d87b80ece1c221c362c7d): MIT, Copyright (c) 2025 Corey Haines. Its
  collector runs on Node.js 24.21.0 (MIT), downloaded unmodified from nodejs.org at install.
* scientific-agent-skills, for the scientific-skills entry (Scientific Skills)
  (K-Dense-AI/scientific-agent-skills, commit 2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5; in
  part in catalog_upstream/scientific-skills: 174 of its 177 skills and the licence, every one offered):
  MIT, Copyright (c) 2025 K-Dense Inc.; most skills name a licence in their front matter,
  often that of the tool they describe (MIT, Apache-2.0, BSD, GPL, CC-BY-4.0 and others), and
  primekg, glycoengineering and phylogenetics say "Unknown". The three skills whose licences
  are not free are left out of its main copy, so they are never downloaded with it as free
  code: what-if-oracle (CC BY-NC-SA 4.0), deepspot-m (PolyForm-Noncommercial-1.0.0) and rowan
  ("Proprietary (API key required)"), each a non-free part of this entry kept apart, each with
  its own licence, below (What-If Oracle, DeepSpot-M and Rowan). Its scientific Python environment's 451 wheels are pinned by
  hash in `adapters/scientific_skills_adapter/requirements.lock`, each under its own
  open-source licence (BSD, MIT, Apache-2.0, LGPL, GPL, MPL, CeCILL, ZPL and the PSF's; PyMuPDF
  2.0 AGPL-3.0, with its built-in layout and 4llm parts and their small models, pymupdf4llm 2.0
  and pymupdf-layout 2.0 being empty packages that only require it; RDKit BSD-3-Clause;
  PyTorch BSD-3-Clause as the CPU-only build); none ships with Haskap. PyMuPDF 2.0's
  corresponding source is mirrored with the pin, as for GPT Researcher (above). The
  skills that need an older Python have environments of their own on python-build-standalone's
  CPython 3.11.18 and 3.10.22 (PSF License; `config/toolchains.yaml` entry_python_3_11 and
  entry_python_3_10), downloaded by sha256 when it is installed.
  * Its other programs and environments: Eclipse Temurin JDK 17.0.21.1+2 (Eclipse Adoptium,
    GPL-2.0 with the Classpath Exception); PathML 3.0.8 (GPL-2.0), python-bioformats 4.1.0 and
    Bio-Formats (GPL-2.0), python-javabridge 4.0.4 (BSD-3-Clause), OpenSlide and
    openslide-python (LGPL-2.1); MAGeCK 0.5.9.5 (BSD-3-Clause), built with GNU Make 4.4.1
    (GPL-3.0); PufferLib 3.0.0, gym 0.23.1 and Box2D (MIT), Raylib 5.5 (zlib); GCC 13.3's
    libstdc++ headers (GPL-3.0 with the GCC Runtime Library Exception), used only to compile;
    omero-py 5.22.1 (GPL-2.0-or-later), ZeroC IcePy 3.6.5 in Glencoe Software's build (GPL-2.0
    with the Ice exception), OMERO.java 5.6.18 (GPL-2.0, with Apache, BSD and MIT parts);
    TileDB-Py 0.36.1, tiledb-cloud 0.14.4 and the TileDB-VCF 0.40.3 images (MIT), bcftools and
    htslib 1.24 (MIT/Expat); DiffDock v1.1.3 and its models, fair-esm 2.0.0 and the ESM2 650M
    weights, ProDy 2.2.0, PyTorch Geometric 2.2.0 with its scatter, cluster, sparse and
    spline-conv builds, e3nn 0.5.1 (MIT); Nextflow 26.04.6 (Apache-2.0), nf-core tools 4.1.0
    and nf-test 0.9.5 (MIT); RELION 5.0.1 (GPL-2.0) with MPICH 4.3.2 (BSD-style), FFTW 3.3.10
    (GPL-2.0-or-later), LLVM OpenMP 22.1.8 (Apache-2.0 with LLVM exceptions), libtiff 4.7.2
    (BSD-style), libpng 1.6.59 (PNG Reference Library License v2) and zlib 1.3.2 (zlib), all
    statically linked into RELION's GPL-2.0 programs; latch 2.77.1 and pz 0.7.1 (MIT); Pi
    0.99.2 with pi-subagents, pi-mcp-adapter, pi-interview and pi-web-access (MIT; their
    dependencies MIT, Apache, BSD, ISC and similar). The QIIME 2 and CellProfiler images
    (BSD-3-Clause) are pulled at run time, never pinned or redistributed.
  * On Linux x86-64, the programs its skills run beside Python, each downloaded unmodified at
    install: LibreOffice 26.8.2 (MPL-2.0, The Document Foundation's own Linux build, as for
    Anthropic Skills), ImageMagick 7.1.2-35 (ImageMagick License, the project's own AppImage, as
    for Godogen), Pandoc 3.14 (GPL-2.0-or-later, as for the Pandoc entry), FFmpeg and FFprobe
    9.0.2 (GPL-3.0-or-later, the portable-ffmpeg-full 0.5.0 wheel, as above), Chrome Headless
    Shell 156.0.8078.4 (as for Playwright Test); and conda-forge's and Bioconda's packages (listed
    under "conda-forge's packages") of GNU Octave 11.3.0 with gnuplot, R 4.5.3 with Seurat, Bioconductor
    3.22's SingleCellExperiment and zellkonverter and the packages they load, ExifTool, MAFFT,
    IQ-TREE, FastTree, trimAl, NCBI's BLAST+, FastQC, fastp, Trim Galore, Salmon, STAR, Subread,
    samtools, bedtools, dcm2niix and ripgrep.
  * More of its Python, on every platform: Kaleido 1.4.0, Choreographer and logistro (MIT,
    Plotly), PDBFixer 1.12.0 (MIT), Parallel's parallel-web-tools (MIT), the Arbor project's
    arbor-agent (Apache-2.0), MultiQC (GPL-3.0-or-later) and, for zellkonverter, AnnData
    (BSD-3-Clause), each with its dependencies in the entry's `envs/*.lock`.
  * On Windows x64, each its project's own Windows build, downloaded unmodified by sha256 at
    install: TinyTeX v2026.11 (below) with the same added packages; poppler-windows 26.09.0
    (oschwartz10612/poppler-windows: Poppler, GPL-2.0-or-later, with the conda-forge libraries
    it ships, each under its own free licence: cairo LGPL-2.1 or MPL-1.1, FreeType FTL or
    GPL-2.0, libpng, libtiff, libjpeg-turbo, OpenJPEG, Little CMS, zlib and others); uv
    0.12.23 (MIT or Apache-2.0); pz 0.7.1 (MIT); Node.js 24.21.0 (MIT). Its environments'
    Windows wheels are pinned by hash in the same lockfiles as their Linux ones, each under its
    own open-source licence (PyTorch, torchvision and PyTorch Geometric's scatter and cluster
    builds as their projects' Windows CPU wheels, BSD-3-Clause and MIT; pyreadline3 and
    colorama BSD-3-Clause, for dxpy).
  * autoskill's environment (`adapters/scientific_skills_adapter/envs/autoskill.lock`):
    sentence-transformers 6.1.0 (Apache-2.0), Transformers 5.22.2 (Apache-2.0), PyTorch 2.9.0
    on the CPU (BSD-3-Clause), httpx 0.28.1 (BSD-3-Clause), PyYAML 6.0.3 (MIT), scikit-learn
    and SciPy (BSD-3-Clause) and their dependencies, each under its own open-source licence;
    and its embedding model, sentence-transformers/all-MiniLM-L6-v2 (Apache-2.0, the
    Sentence-Transformers authors) at commit 1110a243fdf4706b3f48f1d95db1a4f5529b4d41, each
    file by sha256 from Hugging Face, downloaded unmodified at install. Screenpipe and LM
    Studio, which it reads, are the person's own programs, never installed by Haskap.
* awesome-gamedev-agent-skills (gamedev-skills/awesome-gamedev-agent-skills, commit
  c6ca6c41c839b68319ffc08430b99ab768debc32): Apache-2.0, Copyright 2026 Abhishek Barali and
  contributors. Its NOTICE is kept in `catalog_upstream/gamedev-skills/NOTICE`.
* premortem-skill (PabloNAX/premortem-skill, commit c43a3945eff7b3c5c511607b5cbb97fd56aa93e2):
  MIT, Copyright (c) 2026 premortem-skill contributors.
* frontend-slides (zarazhangrui/frontend-slides, commit
  9906a34d640d2111f724544cbc50f7f130569ae1): MIT, Copyright (c) 2025 Zara Zhang. Its PDF export
  runs on Playwright 1.64.1 and playwright-core (Apache-2.0, from the npm registry), Node 24.21.0
  and Chrome Headless Shell 156.0.8078.4, the same pinned builds as Playwright Test (see there).
* superpowers (obra/superpowers, commit 22f0b463e7a5e579904dd6211a520321035526f7): MIT,
  Copyright (c) 2025 Jesse Vincent.
* academic-research-skills v3.24.3 (Imbad0202/academic-research-skills, commit
  36b22af2ff7b463e5f616f1d616a8f0cb7f43c35): CC BY-NC 4.0 (Attribution-NonCommercial 4.0
  International), Copyright (c) 2026 Cheng-I Wu. **Non-free, not part of Haskap**: carried
  unmodified in `nonfree_upstream/academic-research-skills/` with its LICENSE word for word,
  as its licence allows; free for non-commercial use only, and Haskap asks before a plan uses
  it.
* claude-scientific-writer v2.9.1 (K-Dense-AI/claude-scientific-writer, commit
  a2cbb1cc004014493dfe3dcd043f8f3a18134f86; part: 19 skill folders and the licence, all
  offered: paper-2-web runs Paper2All, below, where it is installed): MIT, Copyright (c) 2025 K-Dense Inc.;
  its markitdown skill's LICENSE.txt is Microsoft's MIT. Its scripts' Python wheels are pinned
  by hash in `adapters/scientific_writer_adapter/requirements.lock` (markitdown MIT, magika
  Apache-2.0 with its small built-in file-type model, lifelines MIT, autograd-gamma MIT,
  python-pptx MIT, pdf2image MIT, pypdf BSD-3-Clause, reportlab BSD-3-Clause, pytesseract
  Apache-2.0, and the rest BSD, MIT or Apache-2.0). Its docx, pdf, pptx and xlsx skills are
  Anthropic Skills' own (anthropics/skills, Apache-2.0, below), read from that entry's pinned
  source where it is installed, never copied into this one.
* **TinyTeX** v2026.11 (rstudio/tinytex-releases; TeX Live 2026 under its free licences,
  mostly LPPL, GPL and public domain), for Scientific Writer, Scientific Skills and Pandoc;
  and from TeX Live 2025's frozen archive, for Scientific Writer and Scientific Skills
  tikzposter, beamerposter, a0poster, type1cm, pgfplots, qrcode, sfmath and xurl (LPPL or
  GPL), and for Pandoc cancel (public domain), luacolor, lua-ul, selnolig, xurl, xecjk, ctex,
  luatexbase, ctablestack, everyhook, cyrillic, lh, xetex-devanagari and 51 babel language
  packages (LPPL-1.3 or 1.3c), greek-fontenc (LPPL-1.3 and BSD-2-Clause), luatexja (BSD),
  velthuis (GPL) and the HaranoAji fonts (OFL-1.1); for Pandoc also hyph-utf8's hyphen-*
  pattern packages (each under its own free licence: LPPL, MIT, public domain, GPL, LGPL,
  BSD-style; hyphen-polish Knuth's), ruhyphen and ukrhyph (LPPL), cbfonts (LPPL), cbfonts-fd and
  greek-inputenc (LPPL-1.3) and cm-super (GPL), configured at install by TeX Live's own tlmgr
  library, updmap-sys and fmtutil-sys (on Linux); downloaded unmodified at install. On Windows
  it is TinyTeX's Windows build (TinyTeX-v2026.11.zip), with the Perl TeX Live ships for
  Windows (tlpkg/tlperl; Perl under the Artistic License or GPL).
* **NVIDIA CUDA libraries** (the nvidia-*-cu12 and nvidia-* CUDA 13 wheels from PyPI: cuBLAS,
  CUDA runtime, NVRTC, cuFFT, cuRAND, cuSOLVER, cuSPARSE, cuSPARSELt, NCCL, NVSHMEM, NVTX,
  nvJitLink, cuFile, CUPTI, cuDNN), Copyright NVIDIA Corporation, under NVIDIA's own licence
  (LicenseRef-NVIDIA-Proprietary: the CUDA End User License Agreement and the cuDNN Software
  License Agreement, each in the wheel's `dist-info/licenses/License.txt`). **Not free
  software.** Installed, unmodified, as the GPU layers of Kokoro TTS (with onnxruntime-gpu
  1.31.0, MIT, Microsoft), Docling and AIDE (with PyTorch 2.9.0, torchvision 0.24.0 and
  torchaudio 2.9.0 cu128, BSD-3-Clause, and Triton 3.5.0, MIT), and in godogen's asset-gen
  environment (onnxruntime-gpu 1.31.1 with its cuda and cudnn extras); loaded only on a
  computer with an NVIDIA GPU, and installed only on one (never on a computer without). These
  entries run fully without them, so they stay in "main".
* **CUDA build toolchain** (config/cuda-toolchains.yaml), downloaded at install only where a GPU
  environment compiles CUDA code, used only to build, never in a run: conda-forge's GCC and G++
  11.4.0, libgcc, libstdc++, libgomp and libsanitizer (GPL-3.0 with the GCC Runtime Library
  Exception), binutils 2.40 (GPL-3.0), the glibc 2.17 sysroot (LGPL-2.1-or-later, with
  GPL-2.0-or-later parts) and Linux 3.10's kernel headers (GPL-2.0 with the syscall note); and
  NVIDIA's conda packages of the CUDA 11.7 toolkit (nvcc 11.7.99, cudart 11.7.99 and its dev
  files, CCCL 11.7.91, and the cuBLAS 11.10.3.66, cuSPARSE 11.7.4.91, cuSOLVER 11.4.0.1 and
  cuRAND 10.2.10.91 headers), Copyright NVIDIA Corporation, under the CUDA Toolkit End User
  License Agreement. **Not free software.**
* **godogen_assets** (https://github.com/htdt/godogen_assets, commit
  d637eba8e149548b7410f12de5cdf901eea30c59, by godogen's author): no licence file at that
  commit. **Not free software**: not part of godogen's installation and never carried by Haskap;
  downloaded from its repository only once the person says yes to its having no licence, on a
  godogen run's page. With it, as its setup fetches them: Make-It-Animatable (jasongzy/Make-It-
  Animatable @8fb51382, MIT, Zhiyang Guo) with its submodules Auto-Rig Pro
  (jasongzy/auto_rig_pro @614be17f: GPL-3.0 code, CC0 and royalty-free assets) and KIRI Engine's
  3DGS Render Blender add-on (@c87e663b, GPL-2.0), and FBX2glTF 0.9.7's Linux program
  (BSD-3-Clause, Facebook), which is built with Autodesk's FBX SDK 2019.2 under Autodesk's own
  licence (**not free**); Make-It-Animatable's weights and data (jasongzy/Make-It-Animatable on
  Hugging Face @ca0daf6c), Blender 4.5.14 LTS (GPL-2.0-or-later, the Blender Foundation's Linux
  build), Rhubarb Lip Sync 1.14.0 (MIT, Daniel S. Wolf, with its bundled libraries' licences in
  its LICENSE.md) and MediaPipe's Face Landmarker model (Apache-2.0, Google), each downloaded
  unmodified only after that. Its rig part runs on PyTorch 2.1.2 and torchvision 0.16.2 (CPU
  builds, BSD-3-Clause), torch-cluster 1.6.3 (MIT), pytorch3d 0.7.7 (BSD-3-Clause, Meta;
  MiroPsota's CPU build), fvcore (Apache-2.0) and iopath (MIT) built from their sdists, bpy
  4.3.0 (GPL-2.0-or-later) and gradio 6.28.0 (Apache-2.0); its lipsync part on mediapipe 1.0.1
  (Apache-2.0) with OpenCV contrib 5.0 (Apache-2.0), and PortAudio 19.7.0 (Ross Bencina, Phil
  Burk and the PortAudio contributors; the PortAudio licence, MIT-style, its LICENSE.txt kept
  beside it), built at install from its release's source without a host audio API, for
  sounddevice. Its mesh part runs, on a computer with an NVIDIA GPU, on PyTorch 2.6.0 and
  torchvision 0.21.0 cu124 (BSD-3-Clause, with NVIDIA's CUDA 12 wheels under NVIDIA's licence,
  not free), flash-attn 2.7.3 (BSD-3-Clause), utils3d (MIT), CuMesh, FlexGEMM and TRELLIS.2's
  o-voxel (MIT, Jianfeng Xiang and Microsoft), cubvh (MIT, with parts under NVIDIA's instant-ngp
  Source Code License) and Eigen (MPL-2.0), and NVIDIA's nvdiffrast and nvdiffrec (NVIDIA Source
  Code Licenses: research or evaluation use only, **not free**), built at install on the pinned
  CUDA 12.4 build toolchain (conda-forge's packages of NVIDIA's CUDA 12.4.1: the CUDA Toolkit
  EULA, **not free**, used only to build), with TRELLIS.2-4B, BiRefNet and TRELLIS-image-large's
  decoder (MIT) and the DINOv3 ViT-L/16 mirror (Meta's DINOv3 License, **not free**, accepted
  with the download) downloaded on first use. Its motion part runs on PyTorch 2.6.0 cu124 with
  Kimodo 1.0.0 (Apache-2.0, NVIDIA; its MotionCorrection built with GCC 11.4 against pybind11
  2.11.1, BSD-3-Clause, and Eigen 3.4.0 from cmeel-eigen, MPL-2.0), kimodo-viser and SOMA-X
  (Apache-2.0, NVIDIA; kimodo-viser's web client built at install from its own package-
  lock.json's npm packages: React and React DOM, three.js, Mantine, @react-three/fiber and drei,
  Vite and the rest, MIT for most, others ISC, Apache-2.0 (@mediapipe/tasks-vision,
  @dimforge/rapier3d-compat, draco3d, hls.js, colortranslator, promise-worker-transferable,
  @ampproject/remapping), BSD-3-Clause (react-transition-group, ieee754, source-map, source-map-
  js, @webgpu/types), BSD-2-Clause (css-what, entities), 0BSD (tslib), Python-2.0 (argparse),
  CC-BY-4.0 (caniuse-lite's data) and MIT OR CC0-1.0 (type-fest), each package's licence in its
  folder, only the built client kept; SOMA-X's body model assets, nvidia/SOMA-X v0.3.3,
  Apache-2.0, downloaded once godogen_assets is here) and kimodo-practical (MIT, godogen's
  author), with Meta Llama 3 8B Instruct (the Meta Llama 3 Community License, **not free**: its
  Acceptable Use Policy, no use to improve another large language model, a licence from Meta
  above 700 million monthly users; accepted with the download; "Built with Meta Llama 3"),
  McGill NLP's LLM2Vec adapters (MIT) and Kimodo-SOMA-RP v1.1 (the NVIDIA Open Model License,
  accepted with the download) downloaded on first use on an NVIDIA GPU. Its sfx part runs on
  PyTorch and torchaudio 2.7.1 cu126 with stable-audio-3 (MIT, Stability AI), its Stable Audio 3
  small-sfx model (the Stability AI Community License, with T5Gemma under Google's Gemma Terms
  of Use, **not free**) downloaded with the person's own Hugging Face account once it has
  accepted them. Its image and voice parts run on PyTorch 2.14.0 (BSD-3-Clause) with NVIDIA's
  CUDA 13 wheels (NVIDIA's licence, not free), diffusers @8b3c707e, transformers, accelerate
  (Apache-2.0), bitsandbytes (MIT), torchao (BSD-3-Clause) and qwen-tts 0.1.1 @022e286b
  (Apache-2.0, Alibaba's Qwen team), installed only on a computer with an NVIDIA GPU. Their
  weights are downloaded on first use, after the person says yes: Qwen-Image-2.1 (the Qwen
  Research License: research use only, **not free**, accepted with the download) and
  Qwen3-TTS-12Hz-1.7B VoiceDesign and Base (Apache-2.0).
* **DiffDock's ESMFold path** (Scientific Skills), on an NVIDIA GPU: PyTorch 1.13.1+cu117
  (BSD-3-Clause, with NVIDIA's CUDA 11.7, cuBLAS, cuDNN and NVRTC libraries under NVIDIA's
  licence) and nvidia-cuda-runtime-cu11 11.7.99 (NVIDIA's licence), PyG's pt113cu117 builds
  (MIT), OpenFold @4b410596, DeepSpeed 0.5.9 and DLLogger 1.1.0 (Apache-2.0), fair-esm's esmfold
  extra (dm-tree, ml-collections Apache-2.0; omegaconf BSD-3-Clause; einops MIT), and the
  ESMFold v1 and ESM-2 3B weights (MIT, Meta), installed only on a computer with an NVIDIA GPU,
  the weights downloaded on first use.
* **librsvg** 2.62.4 (its rsvg-convert; LGPL-2.1-or-later) with the libraries it loads,
  conda-forge's packages (listed under "conda-forge's packages"), for the SVG pictures of Pandoc's
  LaTeX PDFs; downloaded unmodified at install.
* **baposter** 2.0 (Brian Amberg and Reinhold Kainhofer; GPL-3.0, its COPYING), for
  Scientific Writer's latex-posters: baposter.cls and COPYING from Google's Code Archive of
  code.google.com/p/baposter (by sha256), downloaded unmodified at install.
* **Poppler** 26.12.0 (its pdftoppm; GPL-2.0-or-later) with the libraries it loads, conda-forge's
  packages (listed under "conda-forge's packages"), for their slide pictures.
* knowledge-work-plugins (anthropics/knowledge-work-plugins, commit
  ac1fedc80c3113d3e2dee55b7c5a17ff887d0c25; for the knowledge-work entry, Knowledge Work):
  Apache-2.0, Anthropic, PBC (the manifests' authors; its LICENSE is the Apache License 2.0 text
  with no copyright line of the project's, followed by a few lines of unrelated text, kept as
  they are). Kept in part, unmodified, in catalog_upstream/knowledge-work: the repository's
  LICENSE and every plugin folder of the repository whole, each with its own LICENSE where it has
  one: Anthropic's bio-research, cowork-plugin-management, customer-support, data, design,
  engineering, enterprise-search, finance, human-resources, legal, marketing, operations,
  pdf-viewer, product-management, productivity, sales and small-business, and the partner-built
  apollo (Apollo.io), brand-voice (Tribe AI), common-room (Common Room), slack
  (slack-by-salesforce, Salesforce) and zoom-plugin (Zoom), each Apache-2.0 as the repository
  and its own LICENSE say. Their connectors (each plugin's .mcp.json) are the services' own
  remote MCP servers, reached on the person's own accounts; nothing of theirs is redistributed.
  What its skills' scripts and servers run on is installed with it, each by its pinned sha256
  and not redistributed: Eclipse Temurin JDK 17.0.21.1+2 (GPL-2.0 with the Classpath exception,
  the Eclipse Adoptium project), Nextflow 26.04.6 (Apache-2.0, Seqera and the Nextflow
  contributors) and Node 26.13.1 (MIT, from nodejs.org), each its project's own published build;
  the PDF viewer's server, @modelcontextprotocol/server-pdf 2.0.4 (MIT, the Model Context
  Protocol project), and its npm dependencies, as `adapters/knowledge_work_adapter/
  package-lock.json` pins them, from the npm registry by their integrity hashes, each under its
  own licence; and the wheels `adapters/knowledge_work_adapter/requirements.lock` and
  `envs/scvi.lock` pin, from PyPI (PyTorch 2.9.0's CPU builds from the PyTorch project's own
  index), each under its own licence: among them pandas, numpy and scipy (BSD-3-Clause),
  statsmodels (BSD-3-Clause), matplotlib (the Matplotlib licence, PSF-based), seaborn
  (BSD-3-Clause), plotly (MIT), DuckDB (MIT), pyarrow (Apache-2.0), scanpy, anndata, mudata and
  muon (BSD-3-Clause, scverse), allotropy (MIT, Benchling), openpyxl (MIT), pdfplumber and
  pdfminer.six (MIT), PyYAML (MIT), the AWS CLI and botocore (Apache-2.0, Amazon), scvi-tools and
  scib-metrics (BSD-3-Clause, scverse), scvelo and squidpy (BSD-3-Clause), PyTorch
  (BSD-3-Clause, the PyTorch Foundation), JAX (Apache-2.0, Google) and huggingface-hub
  (Apache-2.0, Hugging Face); with docrep 0.3.2 (Apache-2.0, Philipp S. Sommer) and loompy 3.0.8
  (BSD-2-Clause, the Linnarsson Lab), built from their PyPI source archives at install. The
  nf-core pipelines, Nextflow plugins, container images and reference data it runs come from
  where they are published, each under its own licence.
* pm-claude-skills v84.0.0 (mohitagw15856/pm-claude-skills, commit
  e0009a385c480fb0b5687e7412df67c7c64f7cee; for the pm-claude-skills entry, PM Claude Skills;
  part: its LICENSE, every skill of skills/, and what its MCP server reads: mcp/,
  bin/lib/inputs.mjs, package.json, skill-tiers.json, schemas/skills, workflows.json and
  skill-dupes-allow.json), kept unmodified in catalog_upstream/pm-claude-skills: MIT, Copyright
  (c) 2026 Mohit Aggarwal. Its MCP server runs on Node 26.13.1 (MIT, from nodejs.org by sha256),
  not redistributed.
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
  GPL-2.0-or-later); qpdf 12.4.4 (Apache-2.0), Poppler 26.12.0 (GPL-2.0-or-later) and
  Tesseract 5.5.6 (Apache-2.0) with the libraries they load, conda-forge's packages on Linux and
  Macs (listed under "conda-forge's packages"), with tessdata_fast's English and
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
* **Matt Pocock Skills** v1.3.2 (matt-pocock-skills; https://github.com/mattpocock/skills, commit
  d1478fcb140db0b93c0c8df17bcfd311844749d0; kept whole, all 38 of its skills offered: the 27 its
  plugin ships and the 11 of its misc and in-progress buckets): MIT, Copyright (c) 2026 Matt
  Pocock. Its pr skill credits Dex Horthy (HumanLayer)'s show-me, as its front matter and
  CREDITS.md say. Kept unmodified in catalog_upstream/matt-pocock-skills. With it are installed,
  each the project's own published build by sha256 and not redistributed: Node.js 24.21.0 (MIT,
  nodejs.org), pnpm 10.34.7 (MIT, the npm registry's tarball), GitHub CLI 2.105.0 (MIT, GitHub)
  and GitLab CLI 1.138.0 (MIT, GitLab); the packages its TypeScript skills install into a
  project come from the npm registry as they run, each under its own licence.
* **Sentry Skills** (sentry-skills; https://github.com/getsentry/skills, commit
  c6bfe453920f579a497019f3b03e8adbf182c32d; kept whole, all 32 skills offered): Apache-2.0,
  Sentry (its LICENSE). security-review's reference material is derived from the OWASP Cheat
  Sheet Series (OWASP Foundation, https://cheatsheetseries.owasp.org/) and is CC-BY-SA-4.0, as
  its skills/security-review/LICENSE says; it is run unmodified. django-perf-review's own
  LICENSE names the Apache License 2.0 of the repository. Kept unmodified in
  catalog_upstream/sentry-skills. With it are installed, each the project's own published build
  by sha256 and not redistributed: uv 0.12.23 (MIT or Apache-2.0, Astral), GitHub CLI 2.105.0
  (MIT, GitHub), Node 26.13.1 (MIT), chrome-devtools-mcp 1.12.0 (Apache-2.0, Google; the npm
  registry's tarball, which carries its own bundled dependencies under their licences, listed
  in its package) and Playwright's Chrome Headless Shell 156.0.8078.4 (see Chrome Headless Shell
  below); what its scripts fetch with uv (PyYAML, MIT; pytest, MIT) and npm comes from PyPI and
  the npm registry as they run, each under its own licence.
* **Homelab Diagram** v0.6.1 (homelab-diagram; https://github.com/Goblinmine/homelab-diagram,
  commit 7cff34280dcec48893fc56ae14effa7050994938; part: its instructions for an AI, README, manual,
  file schemas, examples and LICENSE): MIT, Copyright (c) 2026 Goblinmine. Kept unmodified in
  catalog_upstream/homelab-diagram. With it are installed, each by sha256 and not redistributed:
  its own published build (its GitHub release; with .NET 11, MIT, and the Fira fonts, SIL
  OFL-1.1), Chrome Headless Shell 156.0.8078.4 (Chrome for Testing, run unmodified) and
  websockets 17.4 (BSD-3-Clause, from PyPI). The logos it draws are fetched by its editor, when a
  diagram uses them, from the dashboard-icons collection (Apache-2.0).
* **Rust Anything** v6.4.0 (rust-anything; https://github.com/erkamyaman/rust-anything, commit
  fd46a0fc8378563295dc6b7ce59103c4155fb5c5; part: its skill, docs, plugin files, README and
  LICENSE-MIT): MIT, Copyright (c) Erkam Yaman. Kept unmodified in catalog_upstream/rust-anything.
  With it are installed, each the project's own published build by sha256 and not redistributed:
  its own program (MIT, its GitHub release), Rust 1.99.1 with rustfmt, clippy and its WebAssembly
  and Android targets (MIT or Apache-2.0), wasm-bindgen 0.2.130 (MIT or Apache-2.0), Go 1.27.4
  (BSD-3-Clause), Eclipse Temurin JDK 25 (GPL-2.0 with the Classpath exception), Kotlin 2.5.0
  (Apache-2.0), the .NET 9 SDK (MIT), PowerShell 7.7.1 (MIT), Ruby 3.4.5 as Homebrew builds it (Ruby
  licence or BSD-2-Clause), Node.js 24.21.0 (MIT), uv 0.12.23 (MIT or Apache-2.0) and pytest
  (MIT, from PyPI); on Linux also Zig 0.17.1 (MIT), GNU Make 4.4.1 (GPL-3.0-or-later; conda-forge's
  package) and, from Ubuntu 22.04's packages, the GNU C and C++ libraries' headers and libraries
  (LGPL-2.1-or-later; GPL-3.0 with the GCC Runtime Library Exception), the Linux headers (GPL-2.0
  with the syscall note), and curl's library (curl licence) with what it loads: zlib (zlib), Brotli,
  nghttp2, libpsl, cyrus-sasl's library and database module, Kerberos and libcom_err (MIT and BSD
  licences), OpenSSL (Apache-2.0), OpenLDAP (OLDAP-2.8), libssh (LGPL-2.1-or-later), librtmp
  (LGPL-2.1-or-later), Zstandard and p11-kit (BSD-3-Clause), GnuTLS, libtasn1, libidn2 and
  libunistring, Nettle and GMP (LGPL), keyutils (LGPL-2.1-or-later), libffi (MIT) and Berkeley DB
  5.3 (Sleepycat licence), with PHP 8.6.1 (PHP licence 3.01) and libffi 3.8.3 (MIT) built on the
  person's computer from their pinned sources; and, once the person says yes, Swift 6.4.4
  (Apache-2.0 with the Runtime Library Exception, swift.org) with Ubuntu 22.04's ncurses (MIT) and
  the libraries of conda-forge's its programs load.
* **Claude Skills** v0.5.4 (claude-skills; https://github.com/jeffallan/claude-skills, commit
  c2ab1d07c2fff462407b0ef85423a5422a176f94; part: plugin/ and the repository's LICENSE, all 72
  skills offered): MIT, Copyright (c) 2025 (the repository's LICENSE and plugin/LICENSE name
  no holder; its author is Jeff Allan). Kept unmodified in catalog_upstream/claude-skills. With
  it are installed, each the project's own published build by sha256 and not redistributed:
  uv 0.12.23 (MIT or Apache-2.0, Astral), GitHub CLI 2.105.0 (MIT, GitHub) and the pinned
  Python 3.12 (PSF License) its ticket guard runs on.
* **Cloudflare Security Audit** (cloudflare-security-audit;
  https://github.com/cloudflare/security-audit-skill, commit
  b76cf16b6b6b9d386f37ca15dbc8b4d292c9a7f6; part: skills/, README.md and LICENSE, its
  benchmark folder left upstream): MIT, Copyright (c) 2025-2026 Cloudflare, Inc. Kept unmodified in
  catalog_upstream/cloudflare-security-audit. Its scripts run on Node 26.13.1 (MIT, from
  nodejs.org by sha256).
* **gstack** v1.104.1.0 (gstack; https://github.com/garrytan/gstack, commit
  306ff23b9d2bd7951b7f6c408c7376f3237520c9; kept whole, all 62 of its skills offered): MIT,
  Copyright (c) 2026 Garry Tan. Its NOTICE.md is kept in `catalog_upstream/gstack/NOTICE.md`
  with the licence texts it names in `catalog_upstream/gstack/licenses/`: some files of gstack
  carry material derived from Apache-2.0 and MIT works (impeccable, Pbakaus, Apache-2.0;
  ai-design-skills and redesign-skill, Elaya, MIT; hallmark, MIT; the DESIGN.md specification,
  Google, Apache-2.0; skill-diet, Nico Bailon, MIT; tstack, Theo Browne, MIT; pstack, Lauren
  Tan, MIT), rewritten in gstack's words; its diagram renderer's own
  `lib/diagram-render/THIRD-PARTY-LICENSES.md` names what that bundle holds. Kept unmodified in
  catalog_upstream/gstack. At install, each by its pinned hash and not redistributed: Bun 1.4.4
  (MIT, Oven, from Bun's GitHub releases by its SHASUMS256.txt), which builds a copy of gstack
  as its own `bun run build` does (its compiled browser, PDF and design tools) with the packages
  of gstack's bun.lock (each by its integrity hash; among them Playwright 1.65.0, Apache-2.0,
  Microsoft, with gstack's own patch of playwright-core; sharp, Apache-2.0, with libvips,
  LGPL-3.0-or-later; @huggingface/transformers, Apache-2.0, with onnxruntime-node, MIT; xterm,
  MIT; the Anthropic SDK, MIT; @ngrok/ngrok, MIT or Apache-2.0); Chrome for Testing and Chrome
  Headless Shell 158.0.8127.18 (Google's terms and the Chromium licences they ship, from
  Playwright's CDN; Linux x64 and macOS the files Google's storage records), run unmodified;
  FFmpeg 9.0.2 (GPL-3.0-or-later, the portable-ffmpeg-full 0.5.0 wheel, as above); GitHub CLI
  2.105.0 (MIT) and GitLab CLI 1.138.0 (MIT); gbrain 0.60.776.0 (MIT, Garry Tan,
  https://github.com/garrytan/gbrain, commit 3a360389f152e62ccb627ab96eccfad8a9204e75, GitHub's
  archive of that commit by its sha256, unmodified) with the packages of its own bun.lock
  (among them PGLite, Apache-2.0, ElectricSQL; the Vercel AI SDK, Apache-2.0; the AWS SDK,
  Apache-2.0). Haskap's own wrapper of its Chrome and its live view, its bridge to Capy's API
  and the gh and git gates (adapters/gstack_adapter/shim/) are Haskap's code. Its telemetry and update check are turned
  off by its own settings and never run.
* **Agent Skills by Addy Osmani** 0.6.18 (agent-skills; https://github.com/addyosmani/agent-skills,
  commit e997ac5b9a74eab332d5e9793bb38a38c8cfdd74; kept whole, its 26 skills and 5 agents offered):
  MIT, Copyright (c) 2025 Addy Osmani. Kept unmodified in catalog_upstream/agent-skills. Node.js
  24.21.0 (MIT) is downloaded unmodified from nodejs.org at install; with it, each by its pinned
  hash and not redistributed: @axe-core/cli 4.13.0 (MPL-2.0, Deque Systems) with axe-core
  (MPL-2.0), selenium-webdriver (Apache-2.0) and the rest of its packages, pa11y 9.1.1
  (LGPL-3.0-only, Team Pa11y) with Puppeteer (Apache-2.0) and HTML_CodeSniffer (BSD-3-Clause),
  and chrome-devtools-mcp 1.16.0 (Apache-2.0, Google), from the npm registry
  (`adapters/agent_skills_adapter/package-lock.json`, each under its own licence); Chrome
  Headless Shell 156.0.8078.4 (see Chrome Headless Shell below) and ChromeDriver 156.0.8078.4
  (BSD-3-Clause, the Chromium authors; its THIRD_PARTY_NOTICES.chromedriver kept beside it)
  from Google's Chrome for Testing. Haskap's npx and Chrome wrappers
  (`adapters/agent_skills_adapter/shim/`) are Haskap's own.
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
  (Apache-2.0); CMake 4.4.4 and Ninja 1.13.2; on Linux Valgrind 3.28.1 (GPL-2.0) and GNU Make
  4.4.1 (GPL-3.0), conda-forge's packages, with Ubuntu's Valgrind 3.26.0 for 32-bit programs; and on Linux AFL++ 5.03c (AGPL-3.0-or-later) and ProVerif 2.05 (GPL-2.0),
  built at install from their pinned sources, ProVerif with OCaml 5.5.2 (LGPL-2.1 with the
  OCaml linking exception) built on the pinned Zig 0.17.1 (MIT). Its container steps run on
  rootless Podman 6.2.0 as podman-static builds it (Podman Apache-2.0; crun, passt and
  fuse-overlayfs GPL-2.0-or-later; libfuse LGPL-2.1), the Docker CLI 29.10.0 (Apache-2.0,
  Docker's static build) and kind 0.33.0 (Apache-2.0), each pinned by sha256 in
  `config/toolchains.yaml` (podman, docker_cli, kind), Linux only. CodeQL, which some of its
  skills name, is not part of it: it is its own entry, in the non-free area; Burp Suite is
  not in the catalog. On Windows x64 each tool is its project's own Windows build, pinned the
  same way: Rust's windows-gnu toolchain with rust-mingw (MinGW-w64's runtime, its licences in
  the package); RubyInstaller 3.4.5-1 (BSD-3-Clause, with Ruby and the libraries it carries
  under their own licences); ProVerif 2.05's Windows build (GPL-2.0; it publishes no checksum,
  so it is pinned by its sha256 as downloaded on 2026-12-17); and, in place of LLVM and Make,
  llvm-mingw 20261104 (Martin Storsjo's toolchain, ISC; LLVM 23.1.5 Apache-2.0 WITH
  LLVM-exception; MinGW-w64's headers and runtime under their own permissive licences; GNU Make
  4.4.1, GPL-3.0, as mingw32-make.exe). Its `bash` and `sh` there are the pinned BusyBox
  (busybox-w32, GPL-2.0-only), Haskap's own toolchain. AFL++, Valgrind and the container
  daemon are not installed on Windows.
* **What-If Oracle** (what-if-oracle, a non-free part of the scientific-skills entry; the
  what-if-oracle skill of
  https://github.com/K-Dense-AI/scientific-agent-skills, commit
  2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5, by AHK Strategies (ashrafkahoush-ux), in K-Dense
  Inc.'s collection): CC BY-NC-SA 4.0 (Attribution-NonCommercial-ShareAlike 4.0 International),
  as its SKILL.md declares; the repository's own licence is MIT, Copyright (c) 2025 K-Dense Inc.
  **Non-free, not part of Haskap**: carried unmodified in
  `nonfree_upstream/scientific-skills/what-if-oracle/`
  (the skill's folder and the repository's LICENSE.md, word for word), as its licence allows;
  free for non-commercial use only, changed copies keep the same licence, and Haskap asks
  before a plan uses it whether the work is non-commercial. Its SKILL.md names no copyright
  line. It installs nothing.
* **DeepSpot-M** (deepspot-m, a non-free part of the scientific-skills entry; the deepspot-m
  skill of
  https://github.com/K-Dense-AI/scientific-agent-skills, commit
  2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5, by the Ratschlab, ETH Zurich, in K-Dense Inc.'s
  collection): PolyForm Noncommercial 1.0.0, as its SKILL.md declares; the repository's own
  licence is MIT, Copyright (c) 2025 K-Dense Inc. **Non-free, not part of Haskap**: carried
  unmodified in `nonfree_upstream/scientific-skills/deepspot-m/` (the skill's folder and the repository's
  LICENSE.md, word for word), as its licence allows; free for non-commercial use only, and
  Haskap asks before a plan uses it whether the work is non-commercial. It installs, from PyPI
  by hash and not redistributed (`adapters/scientific_skills_adapter/envs/deepspot.lock`): deepspotm
  1.0.0 (PolyForm Noncommercial 1.0.0, the Ratschlab), PyTorch 2.7.1 and torchvision 0.22.1 as
  their CPU-only builds (BSD-3-Clause), Transformers, PEFT and Accelerate (Apache-2.0), Lightning
  (Apache-2.0), timm (Apache-2.0), the Hugging Face Hub (Apache-2.0), AnnData (BSD-3-Clause) and
  their dependencies, each under its own open-source licence; and its tiling environment
  (Scientific Skills' `envs/histolab.lock`:
  histolab 0.7.0, Apache-2.0; OpenSlide from the openslide-bin wheel, LGPL-2.1; openslide-python
  1.3.1, LGPL-2.1, built from its source archive at install) on python-build-standalone's
  CPython 3.10.22. Its model's weights (https://huggingface.co/ratschlab/DeepSpotM, CC BY-NC-SA
  4.0, gated by its authors) are never installed, carried or mirrored by Haskap: its first run
  downloads them with the person's own approved Hugging Face token, at revision
  48be27af436a50e5c74175680ac2b7b2596a506b, and Haskap keeps that copy only on the person's
  computer, in Scientific Skills' own model cache (removed when it is uninstalled or cleared), for
  their later runs.
* **Rowan** (rowan, a non-free part of the scientific-skills entry; the rowan skill of
  https://github.com/K-Dense-AI/scientific-agent-skills,
  commit 2d2065fb4520fa3f3f2bcf61cff26ec8b7eba4b5, by Rowan Scientific Corporation, in K-Dense
  Inc.'s collection): "Proprietary (API key required)", as its SKILL.md declares, used under
  Rowan's Terms of Service (https://labs.rowansci.com/terms-of-service, last updated September
  17, 2025) with the person's own Rowan account (LicenseRef-Rowan-Terms); the repository's own
  licence is MIT, Copyright (c) 2025 K-Dense Inc. **Non-free, not part of Haskap**, and **not
  carried**: neither its licence nor Rowan's terms grant a right to copy it, so Haskap keeps
  only its record (`nonfree_upstream/scientific-skills/rowan/.haskap-upstream.json`, naming the skill's folder and
  the repository's LICENSE.md), Haskap's mirror never copies it, and each person's own install
  fetches it from K-Dense's repository at that commit, accepted only at the record's tree hash.
  Haskap asks before a plan uses it whether the person's Rowan plan covers the work. It
  installs, from PyPI by hash and not redistributed (`adapters/scientific_skills_adapter/envs/rowan.lock`):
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
  * Its models' runtime: PyTorch 2.9.0, torchvision 0.24.0 and torchaudio 2.9.0 (BSD-3-Clause, the PyTorch
    project's CPU-only builds), docling-ibm-models (MIT), transformers, accelerate,
    huggingface_hub, tokenizers, safetensors and hf-xet (Apache-2.0), opencv-python-headless
    (Apache-2.0; its bundled FFmpeg LGPL-2.1), SciPy (BSD-3-Clause), Rtree (MIT), and the
    rest MIT, BSD or Apache-2.0, as `adapters/docling_adapter/requirements.lock` pins them.
* Its models, downloaded unmodified from Hugging Face at install, not redistributed:
  * docling-layout-heron (commit 8f39ad3c): Apache-2.0, IBM Research.
  * TableFormer, accurate and fast, from docling-models v2.3.0 (commit fc0f2d45):
    CDLA-Permissive-2.0, IBM Research.
* Its OCR: Tesseract 5.5.6 and Leptonica 1.87 with the libraries they load (conda-forge's packages,
  x86-64 and arm64, listed under "conda-forge's packages") and the tessdata_fast
  language data, the same pins and licences as OCRmyPDF's below.
* Its other engines and models: openai-whisper 20250625 (MIT), built from source, and the
  Whisper checkpoints (MIT, fetched on request); tesserocr 2.12.0 (MIT; it bundles libtesseract
  5.5.3 and Leptonica 1.87, Apache-2.0 / BSD-2-Clause); rapidocr 3.10.0 and its PP-OCR ONNX
  models (Apache-2.0); onnxruntime 1.31.0 (MIT); easyocr 1.7.2 (Apache-2.0) with its CRAFT,
  english_g2 and latin_g2 weights (Apache-2.0); python-bidi 0.6.12 (LGPL-3.0); scikit-image,
  shapely, omegaconf and protobuf (BSD-3-Clause), pyclipper and colorlog (MIT), flatbuffers
  (Apache-2.0); semchunk, mpire and tiktoken (MIT), multiprocess and dill (BSD-3-Clause),
  tree-sitter and its C, JavaScript, Python and TypeScript grammars (MIT); numba and llvmlite
  (BSD-2-Clause; llvmlite bundles LLVM, Apache-2.0 with LLVM exception); CodeFormulaV2
  (CDLA-Permissive-2.0, fetched on request), DocumentFigureClassifier v2.5 (MIT), the
  all-MiniLM-L6-v2 tokenizer (Apache-2.0); FFmpeg and FFprobe 9.0.2 (GPL-3.0-or-later, run
  unmodified as separate programs; corresponding source named in the wheel's SOURCE.txt).
* Its MCP server for a coding agent (`adapters/docling_adapter/envs/mcp.lock`, from PyPI by hash, in a
  layer of its own): docling-mcp 3.5.1 (MIT, the Docling contributors), the MCP Python SDK 2.3.0
  with mcp-types, PyJWT and truststore (MIT), cryptography (Apache-2.0 or BSD-3-Clause),
  opentelemetry-api and python-multipart (Apache-2.0), and httpx2, httpcore2, Starlette,
  sse-starlette, Uvicorn and websockets (BSD-3-Clause).
* Its speech, speaker and other OCR parts:
  * whisper-s2t-reborn 1.8.0 (MIT); CTranslate2 4.8.3 (MIT, OpenNMT; its x86-64 wheel carries
    Intel oneMKL, Intel Simplified Software License, and oneDNN, Apache-2.0); PyAV 19.0.2
    (BSD-3-Clause; its wheel bundles FFmpeg's libraries, LGPL-2.1-or-later).
  * Resemblyzer 0.1.4 and its bundled voice encoder weights (Apache-2.0); webrtcvad 2.0.10
    (MIT; its WebRTC VAD code BSD-3-Clause), built from source; librosa 1.0.0 (ISC);
    soundfile 0.14.0 (BSD-3-Clause; it bundles libsndfile, LGPL-2.1); scikit-learn 1.9.1,
    joblib, threadpoolctl (BSD-3-Clause); soxr 1.1.0 (LGPL-2.1, libsoxr); pooch, decorator,
    msgpack, audioread, narwhals, cffi, pycparser, cloudpickle, platformdirs (BSD, MIT or
    Apache-2.0).
  * Its KServe v2 client: tritonclient 2.73.0 (BSD-3-Clause, NVIDIA), grpcio 1.84.1
    (Apache-2.0), python-rapidjson 1.25 (MIT) and ml-dtypes 0.5.4 (Apache-2.0).
* Its optional models, fetched unmodified only when a task asks, not redistributed:
  * RapidOCR's PP-OCRv4/v5/v6 ONNX models (Apache-2.0, RapidAI/PaddleOCR).
  * EasyOCR's recognition models (Apache-2.0, JaidedAI).
  * Distil-Whisper small.en, medium.en, large-v3 and large-v3.5 (MIT, Hugging Face).
  * Whisper tiny, base, small, medium and large on Transformers (Apache-2.0, OpenAI), and
    large-v3-turbo (MIT).
  * WhisperS2T's CTranslate2 conversions by ctranslate2-4you (Apache-2.0; distil-large-v3.5
    MIT).
  * Granite 4.0 1B Speech and Granite Speech 4.1 2B, 4.1 2B Plus, 5.0 2B and 5.0 470M TurboCTC
    (Apache-2.0, IBM).
  * Nemotron Speech Streaming English 0.6B (NVIDIA Open Model License) and Nemotron 3.5 ASR
    Streaming 0.6B (OpenMDW-1.1, NVIDIA).
  * Parakeet CTC 1.1B (CC-BY-4.0, NVIDIA).
  * Tokenizers of all-mpnet-base-v2, paraphrase-multilingual-MiniLM-L12-v2, Granite Embedding
    125M English and 278M Multilingual, nomic-embed-text-v1.5, Qwen3-Embedding-0.6B and
    mxbai-embed-large-v1 (Apache-2.0), and of bge-small-en-v1.5, bge-base-en-v1.5, bge-m3 and
    multilingual-e5-base (MIT).

**PDFMathTranslate (pdf2zh) v1.9.11**

* AGPL-3.0-only, © Byaidu and contributors. https://github.com/PDFMathTranslate/PDFMathTranslate,
  commit 0f0618d3303d064d97e7adb77557b21236c6cee0 (the v1.9.11 tag). Run unmodified as a
  separate program; its complete source is in `catalog_upstream/pdf-math-translate`. Its agent
  mode runs the same pdf2zh's MCP server (`pdf2zh --mcp`) for a host agent, on the same wheels,
  layout model and fonts.
* Dependencies, from PyPI wheels pinned by hash:
  * BabelDOC 0.2.33: AGPL-3.0 (funstory-ai).
  * PyMuPDF 1.25.2: AGPL-3.0 (Artifex).
  * For its Argos translator (a layer of its own): argostranslate 1.11.0, MIT or CC0 (Argos
    Open Technologies); MiniSBD 0.9.5, AGPL-3.0 (LibreTranslate), run unmodified; Stanza
    1.10.1, Apache-2.0 (Stanford NLP); CTranslate2, MIT (OpenNMT); SentencePiece, Apache-2.0
    (Google); spaCy and thinc, MIT (Explosion); PyTorch 2.14.1 (CPU build), BSD-3-Clause.
  * For its backend and mcp extras: Flask 3.1.3, Werkzeug, itsdangerous, Celery 5.6.3, kombu,
    billiard, amqp, vine, click-didyoumean, click-repl (BSD-3-Clause), click-plugins, blinker,
    redis 8.1.0, mcp 1.30.0, pydantic-settings, PyJWT, httpx-sse, jsonschema, referencing,
    rpds-py, tzlocal, wcwidth (MIT), sse-starlette, python-dotenv, prompt-toolkit
    (BSD-3-Clause).
* Data:
  * the argospm-index package index (commit ff90de60728f7c1338ff6b75974e4c89b2442d22): MIT
    or CC0. Argos Translate language packages from argos-net.com, fetched only when a run asks:
    MIT or CC0 per Argos, or their training data's terms (the English-German pair is
    Helsinki-NLP's Opus-MT, CC-BY-4.0). MiniSBD's sentence models (LibreTranslate/MiniSBD
    v0.0.1), converted from Stanza's tokenizers.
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
* The project's own Ubuntu 22.04 build is run unmodified (its programs, libraries and plugins).
* On Linux x86-64 the libraries it loads are installed beside it, unmodified: conda-forge's
  packages (GTS 0.7.6, cairo, pango and the rest: see "conda-forge's packages"), and Ubuntu
  22.04's AAlib 1.4p5, DevIL 1.7.8, LASi 1.1.0 (LGPL-2.0-or-later), ANN 1.1.2
  (LGPL-2.1-or-later), S-Lang 2.3.2 and gpm (GPL-2.0-or-later), ncurses (MIT), libtiff 4.3.0
  (libtiff licence), libmng 2.0.3 (libmng licence) and JBIG-KIT 2.1 (GPL-2.0-or-later).
* On Linux arm64: Debian's binary packages of Graphviz 16.1.1 (graphviz 16.1.1-1, EPL-2.0,
  Debian's copyright file kept at share/doc/graphviz/copyright) and Ubuntu's
  libgts-0.7-5t64 0.7.6+darcs121130-5.2build2 arm64 (LGPL-2.0-or-later, its copyright kept).
* On macOS: the Graphviz project's own Darwin build (EPL-2.0), which loads the person's
  Homebrew libraries (each under its own licence); Haskap ships none of them.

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
* Its extensions httpfs, aws, azure, postgres_scanner, mysql_scanner, ui, unity_catalog, avro,
  delta, ducklake, encodings, excel, fts, iceberg, inet, lance, spatial, sqlite_scanner, tpcds,
  tpch, vortex and vss: MIT, the DuckDB Foundation's, downloaded
  unmodified (signed by the project) from extensions.duckdb.org at install, with the
  open-source libraries each builds in under their own licences (spatial: GDAL and PROJ MIT,
  GEOS LGPL-2.1; delta, lance and vortex: their Rust libraries, Apache-2.0 or MIT; SQLite:
  public domain; fts: the Snowball stemmers, BSD-3-Clause). MotherDuck's extension is not
  part of this entry (see MotherDuck, below).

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
* On Linux x86-64, Tesseract 5.5.6 (Apache-2.0, the Tesseract contributors) with Leptonica 1.87.0
  (BSD-2-Clause) and every library it loads, conda-forge's packages (listed under "conda-forge's
  packages"). On Linux arm64, Debian 13's packages, below.
* Tesseract's language data from tessdata_fast, commit
  87416418657359cb625c412a48b6e1d6d41c29bd (English, orientation and 16 more languages):
  Apache-2.0, Google and the Tesseract contributors.

* Its rapidocr and heic extras, in the same lockfile: rapidocr (Apache-2.0, RapidAI; it bundles
  PaddleOCR's PP-OCRv6 models, Apache-2.0), onnxruntime (MIT), opencv-python-headless (Apache-2.0;
  its bundled libraries under their own licences), shapely (BSD-3-Clause), pyclipper (MIT),
  omegaconf (BSD-3-Clause), numpy (BSD-3-Clause), protobuf (BSD-3-Clause), flatbuffers
  (Apache-2.0), requests (Apache-2.0), pyyaml, six, colorlog, tqdm (MIT/MPL-2.0); pillow-heif
  (BSD-3-Clause; its wheel bundles libheif, LGPL-3.0, and x265, GPL-2.0).
* RapidOCR's other models, fetched on request: PaddlePaddle's PP-LCNet_x1_0_doc_ori (Apache-2.0,
  huggingface.co/PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx at 7330ab70) and the PP-OCRv5/v4
  recognition models (Apache-2.0, RapidAI/RapidOCR on ModelScope, tag v3.10.0).
* Its helper programs on Linux x86-64, each run as a separate program: conda-forge's packages of
  jbig2enc 0.32 (Apache-2.0), pngquant 3.0.3 with libimagequant (GPL-3.0-or-later) and Ghostscript
  10.08.0 (AGPL-3.0-or-later, Artifex Software; source at
  https://github.com/ArtifexSoftware/ghostpdl-downloads/releases/tag/gs10080) with the URW base 35
  fonts (AGPL-3.0 with a font exception) and Adobe's CMaps (BSD-3-Clause) inside it, unmodified;
  and unpaper 7.0.0 (GPL-2.0-only), built at install from its release's source archive, by sha256
  (https://github.com/unpaper/unpaper/releases/tag/unpaper-7.0.0), with conda-forge's FFmpeg 9.1
  libraries (LGPL-2.1-or-later).
* On Linux arm64, Debian 13's own packages of Tesseract 5.5.0, unpaper 7.0.0 (GPL-2.0), jbig2enc
  0.30 (Apache-2.0), pngquant 2.18.0 (GPL-3.0-or-later) and Ghostscript 10.05.1
  (AGPL-3.0-or-later), from snapshot.debian.org, with every library they load, each package's
  copyright file kept with it; and Ubuntu's packages of the URW base 35 fonts 20200910 (AGPL-3.0
  with a font exception) and poppler-data 0.4.12's CMaps (BSD-3-Clause, Adobe).
* On Windows, its helper programs jbig2enc 0.32 (Apache-2.0) and pngquant 3.0.3 with
  libimagequant (GPL-3.0-or-later) are MSYS2's UCRT64 packages, unmodified and run as separate
  programs, with the libraries they load, each package's licence files kept with it: leptonica
  1.87.0 (BSD-2-Clause), libpng 1.6.59 (libpng), libtiff 4.7.2 (MIT-style), libwebp 1.6.0
  (BSD-3-Clause), libjpeg-turbo 3.2.1 (IJG, BSD-3-Clause, Zlib), openjpeg 2.5.4 (BSD-2-Clause),
  giflib 6.1.3 (MIT), jbigkit 2.2 (GPL-2.0), lcms2 2.20 (MIT), LERC 4.3.1 (Apache-2.0),
  libdeflate 1.27 (MIT), zlib 1.4 (Zlib), xz 5.8.5 (0BSD), zstd 1.6.0 (BSD-3-Clause), gettext's
  runtime 1.0 (LGPL-2.1-or-later), libiconv 1.19.1 (LGPL-2.1-or-later), GCC 16.2.0's runtime
  (GPL-3.0-or-later with the GCC Runtime Library Exception) and winpthreads (MIT and
  BSD-3-Clause). Their sources: https://github.com/msys2/MINGW-packages.
* On Windows, its helper program unpaper 7.0.0 (GPL-2.0-only) is MSYS2's UCRT64 package too,
  unmodified and run as a separate program, with the FFmpeg 9.1 libraries it reads and writes its
  pages with (avcodec, avformat, avutil, swresample; GPL-3.0-or-later as MSYS2 builds it) and
  every library they load, from the same pinned packages beside jbig2enc's, each package's
  licence files kept with it where the package has them: aom 3.15.3 (BSD-2-Clause), dav1d 1.5.5
  (BSD-2-Clause), rav1e 0.8.1 (BSD-2-Clause), SVT-AV1 4.3.1 (BSD-3-Clause-Clear), libvpx 1.17.0
  (BSD-3-Clause), x264 0.165 (GPL-2.0-or-later), x265 4.4 (GPL-2.0-or-later), Xvid 1.3.7
  (GPL-2.0-or-later), libjxl 0.13.0 (BSD-3-Clause), highway 1.4.0 (Apache-2.0), libtheora 1.2.0
  (BSD-3-Clause), libogg 1.3.6 (BSD-3-Clause), libvorbis 1.3.7 (BSD-3-Clause), opus 1.6.1
  (BSD-3-Clause), speex 1.2.1 (BSD-3-Clause), LAME 4.1 (LGPL-2.0-or-later), mpg123 1.34.1
  (LGPL-2.1-or-later), opencore-amr 0.1.6 (Apache-2.0), GSM 1.0.24 (TU Berlin's permissive
  licence), liblc3 1.1.3 (Apache-2.0), libsoxr 0.1.3 (LGPL-2.1-or-later), libgme 0.6.6
  (LGPL-2.1-or-later), libmodplug 0.8.9.2 (public domain), libbluray 1.5.0 (LGPL-2.1-or-later),
  zvbi 0.2.46 (GPL-2.0-or-later, LGPL-2.1-or-later, BSD-2-Clause and MIT), libva 2.24.1 (MIT),
  libvpl 2.17.0 (MIT), GnuTLS 3.8.14 (LGPL-2.1-or-later), Nettle 4.0 (LGPL-3.0-or-later or
  GPL-2.0-or-later), GMP 6.3.0 (LGPL-3.0-or-later or GPL-2.0-or-later), libtasn1 4.21.0
  (LGPL-2.1-or-later), p11-kit 0.26.6 (BSD-3-Clause), libidn2 2.3.8 (LGPL-3.0-or-later or
  GPL-2.0-or-later), libunistring 1.5 (LGPL-3.0-or-later or GPL-3.0-or-later), OpenSSL 4.1.1's
  libcrypto (Apache-2.0), libssh 0.12.2 (LGPL-2.1-or-later), SRT 1.5.7 (MPL-2.0), rtmpdump 2.6's
  librtmp (LGPL-2.1-or-later), libxml2 2.15.4 (MIT), librsvg 2.63.5 (LGPL-2.1-or-later), Cairo
  1.18.6 (LGPL-2.1-or-later or MPL-1.1), pixman 0.46.4 (MIT), Pango 1.59.0 (LGPL-2.1-or-later),
  HarfBuzz 15.2.0 (MIT), graphite2 1.3.15 (LGPL-2.1-or-later), FriBidi 1.0.18
  (LGPL-2.1-or-later), libthai 0.1.30 and libdatrie 0.2.14 (LGPL-2.1-or-later), FreeType 2.15.0
  (FTL or GPL-2.0-or-later), Fontconfig 2.18.4 (MIT-style), GLib 2.90.2 (LGPL-2.1-or-later),
  gdk-pixbuf 2.44.8 (LGPL-2.1-or-later), PCRE2 10.50 (BSD-3-Clause), libffi 3.8.3 (MIT), expat
  2.11.0 (MIT), brotli 1.2.1 (MIT), bzip2 1.0.8 (bzip2's BSD-style licence) and GCC 16.2.0's
  OpenMP runtime libgomp (GPL-3.0-or-later with the GCC Runtime Library Exception). Their
  sources: https://github.com/msys2/MINGW-packages.
* Every other language of tessdata_fast at the same commit (Apache-2.0), fetched on request.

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
* Its editable PowerPoint (`--pptx-editable`) is made by LibreOffice 26.8.2 (MPL-2.0, The Document
  Foundation's own builds for Linux, macOS and Windows x64, by their published sha256), the same
  as Anthropic Skills', run unmodified and not redistributed.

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
* **alsa-lib, libudev, Wayland and libxkbcommon** (LGPL-2.1-or-later and MIT), and for Game Dev
  Skills the X11 and GL libraries (MIT and libglvnd's licence): conda-forge's packages (see
  "conda-forge's packages"), at install, for Bevy's and Ebitengine's builds to link against.
* **Node.js 24.21.0** and the **Chrome Headless Shell 156**: as listed for the entries that
  pin them; godogen's web targets use the same pins.
* A godogen game's own libraries (crates, npm and NuGet packages) are the game's, installed
  by its build from their registries under their own licences; none ships with Haskap.
* **Poly Haven** assets (HDRIs, textures, models) that Blender MCP imports on request: CC0
  1.0 (public domain), downloaded from Poly Haven at run time; none ships with Haskap.

The entries below install a publisher's own program, which Haskap downloads from that
publisher at install and never carries. Each is **non-free and not part of Haskap**; nothing
in Haskap requires it. The Android SDK is what Android Skills (below) needs.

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
  downloaded from Adoptium's GitHub release; and Google's Android CLI 1.1.17205650 (Linux
  x86-64 and arm64, Google's own builds from its versioned address, each by the sha256 Google
  publishes beside it; a closed program of Google's, for which Google publishes no separate
  licence), run with its usage reports off. The agreement names no copyright line.
* **MotherDuck** (MotherDuck Corporation), an entry of its own. MotherDuck's terms of service,
  its Master Subscription Agreement (LicenseRef-MotherDuck-Terms), which license its DuckDB
  extension (the "MotherDuck Plug-In") to its customers for reaching MotherDuck's service, and
  which the person reads and accepts in its Setup before anything is installed. Its record,
  `nonfree_upstream/motherduck`, is the agreement's text (`TERMS.txt`, last updated
  2026-10-05), as https://motherduck.com/terms-of-service/ gives it (its
  `<main id="main-content">`, a line per text), pinned by sha256
  c468eda6a058a95b020f205acbd01fc0adefa7a0ca47a4ea26c6326845280470. Installed from the
  publishers' own downloads, each by sha256: DuckDB v1.5.6's command-line builds (MIT,
  Stichting DuckDB Foundation; commit 069cc9f9b5be802405797faecc284961b07c70ef) and its
  extensions as for DuckDB above, at v1.5.6, from GitHub and extensions.duckdb.org; MotherDuck's
  extension loader (motherduck, extensions.duckdb.org) and the build it loads
  (motherduck_impl v1.5.6-2026-11-616, ext.motherduck.com). The agreement names no copyright
  line.
* **opengrep-rules** (Semgrep, Inc. and the opengrep contributors), an entry of its own:
  https://github.com/opengrep/opengrep-rules, commit f1d2b562b414783763fd02a6ed2736eaed622efa (no
  tag; the repository is archived), the opengrep project's fork of semgrep-rules. Its licence,
  LicenseRef-Commons-Clause-LGPL-2.1, is the "Commons Clause" License Condition v1.0 on the LGPL
  2.1 (licensor Semgrep, Inc.), which does not grant the right to sell the rules or a product or
  service whose value derives from them. The person reads and accepts it in its Setup before
  its rules are fetched. Its record, `nonfree_upstream/opengrep-rules`, keeps only its `LICENSE`
  and `README.md`. The rules are downloaded at install from GitHub's archive of that commit
  (codeload.github.com), by sha256
  9a5f1cd5c625418cc1c776120123e2d4371df9bb66e099426b17c3488e13619d, and never carried. It runs
  opengrep 1.33.1 (LGPL-2.1-only, as above).
* **Paper2All** (`paper2all`; Yuhang Chen, Tianpeng Lv, Siyi Zhang, Yixiang Yin, Yao Wan,
  Philip S. Yu and Dongping Chen), an entry of its own: https://github.com/YuhangChen1/Paper2All,
  commit 0639654f6dc023c0372de5e7f0484e03e5b25c25. It has no licence (LicenseRef-No-Licence: no
  licence file at its root, none named in its README; its bundled hallo2 is MIT), so no one is
  given permission to use, copy, change or share it; the person reads and accepts what that means
  in its Setup before anything is fetched, and uses it at their own discretion. Its record,
  `nonfree_upstream/paper2all`, is choosealicense.com's "No License" page (`TERMS.txt`:
  github/choosealicense.com, `no-permission.md` at commit
  c2a822fb9f7fdc045b5e5364213a797fe07d4cbd, CC BY 3.0), pinned by sha256
  27590aa84038ff7b4430e5af950023a77057e4183d77f2194f730a9c9da3d7bb. Paper2All is downloaded at
  install from GitHub's archive of that commit (codeload.github.com, sha256
  0ab9c01ea8d12bb153dabfff6d60b77b176a77e1ea8d956e4252bccb6ce9d530) and its DocLayout-YOLO model
  (AGPL-3.0) from the same repository's Git LFS storage (sha256
  9a2ee0220fe3d9ad31b47e1d9f1282f46959a54e4618fce9cffcc9715b8286e2), never carried; it vendors
  camel (Apache-2.0, CAMEL-AI.org) and docling (MIT). Beside its poster module: Paper2Poster
  (Paper2Poster/Paper2Poster, commit 70fc6f7b778bc8c9bfecc22875eff66f4eb65f93; MIT, Copyright
  (c) 2025 Paper2Poster), its utils, camel, docling, config and logo_store with its LICENSE,
  from GitHub's archive of that commit (sha256
  3f6fa9f3a74c48bfd85f1e75dcb4fc43269fdf01b130d720a7fb3087d78447ae). Also pinned, each by sha256:
  docling-models v2.1.0 (docling-project, commit 36bebf56681740529abd09f5473a93a69373fbf0,
  CDLA-Permissive-2.0), EasyOCR's craft_mlt_25k and latin_g2 (JaidedAI, Apache-2.0), tiktoken's
  o200k_base and cl100k_base (OpenAI, MIT), Chromium Headless Shell 134.0.6998.35 (Playwright's
  build 1161), LibreOffice 26.8.2 as for Anthropic Skills, and Poppler 26.12.0 (GPL-2.0-or-later) with
  the libraries it loads, conda-forge's packages (listed under "conda-forge's packages"). For
  Paper2Video, on a computer with an NVIDIA GPU: Tectonic 0.17.0 (MIT) and FFmpeg 9.0.2
  (GPL-3.0-or-later, the portable-ffmpeg-full 0.5.0 wheel) as above; an environment of its own
  hash-locked in `adapters/paper2all_adapter/envs/paper2video.lock` (PyTorch 2.7.0 BSD-3-Clause
  with NVIDIA's CUDA 12.6 libraries under NVIDIA's own licence, WhisperX BSD-2-Clause,
  elevenlabs MIT, the rest under their own licences), with openai-whisper 20250625 (MIT), moviepy
  1.0.3 (MIT), julius 0.2.7 (MIT), docopt 0.6.2 (MIT) and antlr4-python3-runtime 4.9.3
  (BSD-3-Clause) built from PyPI's sources; and its speech models fetched on first use, each by
  sha256: Systran/faster-whisper-large-v3 (commit edaa852ec7e145841d8ffdb056a99866b5f0a478, MIT),
  torchaudio's wav2vec2_fairseq_base_ls960_asr_ls960 (download.pytorch.org; fairseq's, MIT) and
  openai-whisper's base.pt (MIT). marker's fallback models, fetched on first use on an NVIDIA
  GPU after the person accepts their terms: vikp/surya_det3 (467ee9ec33e6e6c5f73e57dbc1415b14032f5b95),
  vikp/surya_rec2 (6611509b2c3a32c141703ce19adc899d9d0abf41), datalab-to/surya_layout
  (7ac8e390226ee5fa2125dd303d827f79d31d1a1f) and vikp/surya_tablerec
  (8bca165f81e9cee5fb382413eb23175079917d14), each CC BY-NC-SA 4.0 (**non-commercial, not free**),
  and vikp/texify (ce49c1fe10842e78b8be61f9e762b85ac952807d, CC BY-SA 4.0), as their model cards
  say. Its
  Python environment is its own requirements.txt, hash-locked in
  `adapters/paper2all_adapter/requirements.lock` (each package under its own licence; PyTorch's
  CPU builds BSD-3-Clause; python-pptx from Force1ess/python-pptx commit dc356685, MIT), and on an
  NVIDIA GPU its CUDA 12.4 builds with NVIDIA's libraries (NVIDIA's own licence). It gives
  Scientific Writer's paper-2-web skill (MIT, as above). Paper2All names no copyright line.
* **SteamCMD** (`steamcmd`, Valve Corporation), an entry of its own. Valve's Steam Subscriber
  Agreement (LicenseRef-Steam-Subscriber-Agreement), which SteamCMD is used under with the
  person's own Steam account, and which the person reads and accepts in its Setup before
  anything is installed. Its record, `nonfree_upstream/steamcmd`, is the agreement's text
  (`TERMS.txt`, last updated 2026-09-10) as Open Terms Archive recorded
  https://store.steampowered.com/subscriber_agreement/english/ (OpenTermsArchive/contrib-versions,
  commit 70b40b5ea16f152a30f852587da7a5057a2fd2ab, `Steam/Terms of Service.md`), pinned by sha256
  c6608fe707e0d7fe8db0b7875091a3be928bbed296342181f97898afbe5a7c1f. Installed from Valve's own
  bootstrapper (steamcmd_linux.tar.gz from steamcdn-a.akamaihd.net, by sha256
  cebf0046bfd08cf45da6bc094ae47aa39ebf4155e5ede41373b579b8f1071e7c), never carried; SteamCMD then
  updates itself from Valve's servers. It gives Game Dev Skills' steam-publish skill (Apache-2.0,
  as above). The agreement names no copyright line.
* **Unity CLI** (`unity-cli`, Unity Technologies), an entry of its own. Unity's Terms of Service
  (LicenseRef-Unity-Terms-of-Service), which the Unity CLI and the person's own Unity editors are
  used under with their own Unity account and licence, and which the person reads and accepts in
  its Setup before anything is installed. Its record, `nonfree_upstream/unity-cli`, is the terms'
  text (`TERMS.txt`, last updated 2026-11-16) taken from https://unity.com/legal/terms-of-service
  (the text of its one `div data-block-type="mangoRichText"`), pinned by sha256
  ca412d2523182af32e6ebc426cb3249853b371b79ff7bedde36679dd56c09e14. The Unity CLI 1.1.0 is
  downloaded at install from public-cdn.cloud.unity3d.com (unity-linux-x64, sha256
  780c785eda7479eed2edb8d151c490bf33b540ebb08972965e8d48263bb68ab0; unity-linux-arm64, sha256
  f981954e87c08cef32df5084acaea0cc88c714db2e238ab9a42f0b46ea872a51), never carried; the editors
  are the person's own. It gives Game Dev Skills' unity-* skills (Apache-2.0, as above). The
  terms name no copyright line.
* **Unreal Engine** (`unreal-engine`, Epic Games, Inc.), an entry of its own with nothing
  installed. Epic's Unreal Engine End User License Agreement (LicenseRef-Unreal-Engine-EULA),
  which the person's own Unreal Engine installation is used under, and which the person reads
  and accepts in its Setup. Its record, `nonfree_upstream/unreal-engine`, is the EULA's text
  (`TERMS.txt`) as the Internet Archive recorded https://www.unrealengine.com/en-US/eula/unreal
  on 2026-03-01
  (https://web.archive.org/web/20260301073606id_/https://www.unrealengine.com/en-US/eula/unreal,
  the text of its one `div class="eula-key-body"`), pinned by sha256
  49b69dd12597d181a38e3980a145c33383959a04a7217a2b1f5ab43f4db102c7. The engine is never
  downloaded or carried. It gives Game Dev Skills' unreal-* skills (Apache-2.0, as above).

## Catalog entries: media

* **kokoro-onnx** 0.6.1 (thewh1teagle): MIT, https://github.com/thewh1teagle/kokoro-onnx, commit
  659b166caeabd56004f648e1e86a1f01d57eaf93 (the v0.6.1 tag), in `catalog_upstream/kokoro-onnx`.
  * **Kokoro-82M v1.0** weights and voices (hexgrad): Apache-2.0, as the int8 ONNX export
    from kokoro-onnx's `model-files-v1.1` release.
  * Installed as wheels and run unmodified, both loaded by kokoro-onnx:
    espeakng-loader 0.2.4, which bundles espeak-ng (GPL-3.0-or-later), and phonemizer
    3.6.0 (GPL-3.0).
  * onnxruntime 1.31.0: MIT.
  * Its Japanese (Linux), installed as a layer and run unmodified: misaki-fork 0.9.6
    (Apache-2.0), fugashi 1.5.2 (MIT; its wheel bundles MeCab, BSD-3-Clause, also GPL/LGPL),
    jaconv 0.5.0 (MIT), mojimoji 0.0.13 (Apache-2.0), unidic 1.1.0 (MIT, built from PyPI's
    source), pyopenjtalk 0.4.1 (MIT, built from PyPI's source, with its bundled Open JTalk 1.10
    and hts_engine API, Modified BSD, Nagoya Institute of Technology), plac 1.4.7 (BSD), wasabi
    0.10.1 (MIT), requests 2.34.2 (Apache-2.0), tqdm 4.70.1 (MPL-2.0 and MIT), urllib3 (MIT),
    idna (BSD-3-Clause), certifi (MPL-2.0), charset-normalizer (MIT).
  * UniDic 3.1.0 (unidic-cwj, the UniDic Consortium): BSD-3-Clause, GPL-2.0 or LGPL-2.1 at the
    user's choice (its licenses/COPYING), the archive unidic-py's `python -m unidic download`
    fetches, fetched only when Japanese is first read.
  * Kokoro-82M v1.0 and v1.1-zh at full precision (kokoro-v1.0.onnx, kokoro-v1.1-zh.onnx) and
    half precision (.fp16.onnx), hexgrad's weights (Apache-2.0) as kokoro-onnx's own
    `model-files-v1.1` release exports them, fetched only when a task asks for that precision.
  * Its Hebrew (every platform), installed as a layer and run unmodified: renikud-onnx 0.1.1
    (CC-BY-4.0, thewh1teagle), with its declared huggingface-hub 2.4.0 and hf-xet 1.8.0
    (Apache-2.0), httpx2 and httpcore2 2.16.2 (BSD-3-Clause), anyio, filelock, h11, PyYAML and
    truststore (MIT), click, fsspec and idna (BSD-3-Clause), tqdm (MPL-2.0 and MIT).
  * renikud's Hebrew G2P model (CC-BY-4.0, Maxim Melichov, Yakov Kolani and Morris Alper,
    huggingface.co/renikud/renikud at a59c632c), fetched only when Hebrew is first read.
  * Kokoro Hebrew NC (thewh1teagle/kokoro-hebrew-nc at 07e2334f: model, voices-hebrew.bin with
    he_shaul, config.json), converted from avris/kokoro-hebrew-saspeech, trained on SASPEECH
    (© the Israeli Public Broadcasting Corporation, recordings of Shaul Amsterdamski): free for
    non-commercial use only under SASPEECH's terms (https://www.openslr.org/134/: not for
    commercial, broadcast or political needs, nor in a way that harms Shaul Amsterdamski or the
    IPBC or suggests their endorsement). Fetched unmodified only for a run its person says is
    non-commercial, never carried.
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
  * On Linux arm64, where the MLT project publishes no image, run unmodified as Debian's own
    binary packages, from snapshot.debian.org at snapshot 20261122T203011Z (sid, arm64 and
    all), each by the sha256 of Debian's signed package index, unpacked over Debian's
    `docker.io/library/debian` image (tag sid-20261123-slim, index
    sha256:221cb1673dc474811ff69c5d40750ad1c7043b45df553072709a58328b6a156e); the full list
    of 427 packages, their versions, sha256s and licences is in
    `adapters/mlt_adapter/debian-arm64.json` (`debs`, `licences`), each package's copyright
    file kept in the image at /usr/share/doc/<package>/copyright. Among them: MLT 7.42.0-1
    (melt, libmlt7, libmlt++7, libmlt-data: LGPL-2.1+, some modules GPL-2+ or GPL-3+), FFmpeg
    7:9.0.2-6+b1 (LGPL-2.1+ and GPL-2+/GPL-3+ parts, with libx264, GPL-2+), Qt 6.11 (LGPL-3 or
    GPL-2, GPL-3 with the Qt exception), OpenCV 4.10 (Apache-2.0, BSD-3-Clause), frei0r-plugins
    3.7.1 (GPL-2+, some AGPL-3+, LGPL and Expat parts), vid.stab (GPL-2+), Rubber Band (GPL-2+),
    SDL 2 (Zlib), Xvfb and the X libraries (MIT/X11), dumb-init (Expat), the LADSPA and VST
    plugins blepvco, blop, bs2b-ladspa, caps, cmt, csladspa, fil-plugins, mcp-plugins, omins,
    rev-plugins, ste-plugins, swh-plugins, tap-plugins, vco-plugins, wah-plugins,
    lsp-plugins-ladspa/-vst and dpf-plugins-ladspa/-vst (GPL-2+, LGPL), fonts-liberation
    (SIL-OFL-1.1), fonts-dejavu-core and ttf-bitstream-vera (Bitstream Vera); all from
    Debian's main archive, so free under the Debian Free Software Guidelines (the licences
    the lock records: GPL-2+, Expat, LGPL-2.1+, BSD-3-Clause, Apache-2.0, ISC, public
    domain, GPL-3+, BSD-2-Clause, LGPL-2+, MIT, Zlib, CC0-1.0, LGPL-3, BSL-1.0, MPL-2.0, FTL,
    IJG, OFL-1.1 and others as each copyright file says).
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
    On a Mac that wheel carries Martin Riedl's GPL build of FFmpeg 9.0.2 (its source in
    mrkbac/portable-ffmpeg release ffmpeg-9.0.2-1, macos sources).
  * Its lockfile also installs sharp 0.35.5 (Apache-2.0) with `@img/sharp-<platform>` and
    `@img/sharp-libvips-<platform>` 1.3.4 (libvips 8.18.7, LGPL-3.0-or-later, with the libraries
    it bundles under their own licences, as a separate shared library), and
    `@esbuild/<platform>` 0.28.2 (MIT).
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
  * On Linux arm64: `@ffmpeg-installer/linux-arm64` 4.1.4 (GPL-3.0; johnvansickle.com's static
    build N-49006-gd81913e680) and ttyd 1.7.7's aarch64 build.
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
    SudachiDict (Apache-2.0), spacy-pkuseg (MIT) and pymorphy3 (MIT). Its Italian and Greek
    pipelines 3.8.0 (CC BY-NC-SA 3.0, from the UD Italian ISDT and UD Greek GDT treebanks) are
    fetched unmodified from explosion/spacy-models only for a run its person says is
    non-commercial, never carried.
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
* **Claude Code** 2.1.332 (claude-code): Anthropic's own licence, not open source; see
  "Installed, not included". **Non-free, not part of Haskap**; downloaded from its publisher
  and never carried. It has no source record.
* **OpenCode** v2.2.7 (https://github.com/anomalyco/opencode, commit
  fedc6f208aa2bd54c1019227214568083f6380ad): MIT, © 2025 opencode. Its release build is run
  unmodified; its source is kept in part under `catalog_upstream/opencode`.
* **ripgrep** 15.1.0: Unlicense OR MIT, Andrew Gallant. Downloaded at install.
* **pi** v0.85.1 (https://github.com/earendil-works/pi, commit
  d981de1229ef899957bbe968bc8dcda02a21f477): MIT, © 2025 Mario Zechner. Its npm release
  (`@earendil-works/pi-coding-agent` 0.85.1, with `pi-ai`, `pi-agent-core`, `pi-tui`, `chord` and
  `pi-telemetry`) is installed by npm ci from its own shrinkwrapped tree, run unmodified; its
  dependencies (165 packages: MIT, Apache-2.0, BSD-3-Clause, ISC, BlueOak-1.0.0, 0BSD,
  Unlicense) are downloaded at install, each by its registry integrity. Its source is kept
  under `catalog_upstream/pi`.
* **Gemini CLI** v0.68.0 (https://github.com/google-gemini/gemini-cli, commit
  5a5c7180ff3f0a02511f54b54db7f228d4982a30): Apache-2.0, © 2025 Google LLC. Its npm release
  (`@google/gemini-cli` 0.68.0, one bundle) is installed by npm ci from the adapter's lockfile,
  run unmodified, with its optional native terminal module for this platform
  (`@lydell/node-pty` 1.1.0, MIT); `@github/keytar` (MIT) is listed by it but never built.
  Each package is downloaded at install by its registry integrity. Its source is kept under
  `catalog_upstream/gemini-cli`.
* **Qwen Code** v0.27.2 (https://github.com/QwenLM/qwen-code, commit
  f42fe0f3251172c1174d00382ece522eafb3c6c2): Apache-2.0, © 2025 Google LLC, © 2025 Qwen. Its
  npm release (`@qwen-code/qwen-code` 0.27.2, one bundle) is installed by npm ci from the
  adapter's lockfile, run unmodified, with its optional packages for this platform: its
  terminal module (`@lydell/node-pty` 1.2.0-beta.10, MIT), its image library (`sharp` 0.35.4,
  Apache-2.0, with libvips's prebuilt build `@img/sharp-libvips-*` 1.3.3, LGPL-3.0-or-later,
  used as the shared library it ships as), Bun 1.4.4 for its full-screen renderer
  (`@oven/bun-*`, MIT), its clipboard (`@teddyzhu/clipboard` 0.0.5, MIT) and audio capture
  (`@qwen-code/audio-capture` 0.27.2, Apache-2.0, its prebuilt module; no install script
  runs). Each package is downloaded at install by its registry integrity. Its source is kept
  under `catalog_upstream/qwen-code`.
* **Aider** v0.86.2 (https://github.com/Aider-AI/aider, commit
  253f0368b873ba30d8ee26e463718f0c03614ddf): Apache-2.0, © Paul Gauthier and the Aider
  contributors. Run unmodified from its source under `catalog_upstream/aider`, on an
  environment of its own declared requirements with its browser GUI's (Streamlit, Apache-2.0)
  and page scraper's (Playwright for Python, Apache-2.0), pinned by its release's own
  constraints and hash-locked in `adapters/aider_adapter/requirements.lock` (litellm MIT,
  tree-sitter and its language pack MIT and others, each under its own licence as its wheel
  states).
  Its help extra: llama-index-core 0.14.14 and llama-index-embeddings-huggingface 0.6.1 (MIT,
  LlamaIndex), sentence-transformers 5.2.2 (Apache-2.0), Transformers 5.1.0 and tokenizers
  0.22.2 (Apache-2.0), safetensors 0.7.0 (Apache-2.0), scikit-learn 1.8.0 and threadpoolctl
  3.6.0 (BSD-3-Clause), nltk 3.9.2 (Apache-2.0), and PyTorch 2.10.0 (BSD-3-Clause; the PyTorch
  project's CPU-only builds from download.pytorch.org on Linux, PyPI's on a Mac with Apple
  silicon), by hash. Its embedding model BAAI/bge-small-en-v1.5 (MIT, the Beijing Academy of
  Artificial Intelligence) at 5c38ec7c405ec4b44b94cc5a9bb96e735b38267a, fetched from
  huggingface.co by sha256 when a run first asks /help. Its scraper's browser: Chrome Headless
  Shell 145.0.7632.6 (BSD-3-Clause and its components' licences), the build its Playwright
  1.58.0 pins (revision 1208), from Playwright's CDN by sha256; and pandoc 3.13
  (GPL-2.0-or-later, its static build from github.com/jgm/pandoc, by sha256), run unmodified.
  None is redistributed.
* **Kimi CLI** 1.51.0 (https://github.com/MoonshotAI/kimi-cli, commit
  5c7db06c24a175b17a3fb44fa58872235c1888e8): Apache-2.0, © 2025 Moonshot AI (its NOTICE also
  credits OpenAI Codex, Apache-2.0, for its skill-creator skill). Run unmodified from its
  release wheels (kimi-cli, and its workspace packages kosong 0.56.0 and pykaos 0.9.0, each
  Apache-2.0), on an environment pinned by its own uv.lock and hash-locked in
  `adapters/kimi_cli_adapter/requirements.lock` (each package under its own licence as its
  wheel states). ripgrepy 2.2.0 (GPL-3.0, https://github.com/securisec/ripgrepy), a dependency
  it declares and does not import, is built from PyPI's source archive at install and
  installed as a separate, unmodified package. ripgrep 15.0.0 (Unlicense OR MIT,
  https://github.com/BurntSushi/ripgrep) is downloaded from its GitHub release. Its source,
  with its LICENSE and NOTICE, is kept under `catalog_upstream/kimi-cli`.
* **Roo Code CLI** 0.1.17 (https://github.com/RooCodeInc/Roo-Code, tag cli-v0.1.17, commit
  3e237e60616a1ea9c0b8477de3a74ba942de7af2): Apache-2.0, © 2025 Roo Code, Inc. Its release
  tarball (the CLI's bundle and the Roo Code extension's bundle, with the npm packages they
  bundle, each under its own licence; esbuild-wasm, MIT; tree-sitter grammars and tiktoken as
  WebAssembly, MIT; ripgrep, Unlicense OR MIT) is downloaded unmodified from its GitHub release
  by its sha256. On Windows x64, which it publishes no build for, the same release's linux-x64
  tarball gives its JavaScript alone (its bundle, the extension's bundle and .env), and ripgrep
  15.0.0 (Unlicense OR MIT, https://github.com/BurntSushi/ripgrep), the release its
  @vscode/ripgrep pins, is downloaded unmodified from ripgrep's own GitHub release
  (x86_64-pc-windows-msvc) by its sha256 and size. Its Node packages are installed by npm ci from
  `adapters/roo_cli_adapter/package-lock.json` (ink, react, @inkjs/ui, @trpc/client and
  @trpc/server, commander, fuzzysort, p-wait-for, superjson, zustand and their dependencies:
  MIT, with signal-exit ISC, type-fest MIT OR CC0-1.0 and typescript Apache-2.0), each by its
  registry integrity, no install script run. Its source, with its LICENSE, is kept under
  `catalog_upstream/roo-cli`.
* **butler** 15.32.0 (https://github.com/itchio/butler, tag v15.32.0): MIT, itch.io. Claude Code
  Game Studios' upload tool, downloaded unmodified at install from itch.io's own builds
  (broth.itch.zone), each by its sha256; it bundles 7-Zip's 7z.so (LGPL-2.1 with unRAR
  restriction) and libc7zip (MIT).
* **Playwright** (`@playwright/test`, `playwright`, `playwright-core`) 1.64.1
  (https://github.com/microsoft/playwright, commit cfe490d941f992655948eee8fd4fd94e1c4234bf):
  Apache-2.0, © Microsoft Corporation. Its `LICENSE` and `NOTICE` are in
  `catalog_upstream/playwright-test`.
* **Chrome Headless Shell** 156.0.8078.4 (Chrome for Testing): under Google's licence
  terms, plus the `LICENSE.headless_shell` shipped in its archive. Downloaded at install,
  not redistributed. For Linux x86-64 and ARM64 and macOS (Intel and Apple silicon), each build
  by the sha256 of the zip Chrome for Testing publishes (its MD5 checked against Google's own
  record); Node.js likewise for each, as `config/toolchains.yaml` pins it. For its visible
  browser, on Linux x86-64 and ARM64, **Chrome for Testing** 156.0.8078.4 of the same release, whole
  (Google's licence terms, as its archive's `ABOUT` says), likewise.
* **Firefox** 157.0 (MPL-2.0), **WebKit** 27.2 (LGPL-2.1 and BSD) and **FFmpeg** (LGPL-2.1, its
  licence in its archive), Playwright's own builds of each for Linux (revisions 1555, 2370 and
  1013), downloaded at install from Playwright's address by their sha256, not redistributed; with
  WebKit, the libraries it loads: about 220 packages of Ubuntu 22.04, unmodified, downloaded from
  Ubuntu's own archive (snapshot.ubuntu.com) by their sha256, not redistributed, each with its
  copyright file beside it (among them GLib, GTK 4, Enchant and libmanette, LGPL-2.1+; GStreamer and its
  plugins, LGPL-2.1+; Ubuntu's build of FFmpeg with x264 and x265, GPL-2.0+; Mesa, MIT; LLVM 15,
  Apache-2.0 with LLVM exceptions; HarfBuzz, HIDAPI and libevdev, MIT and BSD; the DejaVu fonts,
  Bitstream Vera's licence).
* **Node.js** 24.21.0: MIT. Its `LICENSE` is kept in the installation.

**Ralph Orchestrator** v2.12.0 (https://github.com/mikeyobrien/ralph-orchestrator, commit
7d36cc76495e2145699d0191d35414f0e9d7a801).

* MIT License, Copyright (c) 2025 Ralph Orchestrator Contributors.
* The source is kept unmodified in catalog_upstream/ralph-orchestrator.
* It runs as the project's own release build, installed as pinned by sha256, which ships
  the same LICENSE. Its build entry point runs the code-assist hat collection built into that
  binary, unmodified.
* Its web dashboard (frontend/ralph-web, MIT, the same project's) is built from that source,
  unmodified, at install with the pinned Node.js, from the npm packages
  `adapters/ralph_orchestrator_adapter/web/package-lock.json` pins by integrity (React, Vite,
  Tailwind CSS, React Flow and their dependencies: MIT, ISC, MPL-2.0, Apache-2.0, BSD-3-Clause,
  0BSD, BlueOak-1.0.0, and caniuse-lite's data CC-BY-4.0). Installed from the npm registry,
  not redistributed.
* On Windows x64, for which the project publishes no build, Haskap builds the same commit's
  source, unmodified (GitHub's archive of it, pinned by sha256), at install in Windows'
  sandbox with no network, and keeps only ralph.exe, its LICENSE and README. The build uses
  **Rust** 1.100.0 for x86_64-pc-windows-gnu (rustc, cargo, the standard library and
  rust-mingw, MinGW-w64's linker, dlltool and runtime; The Rust Project Developers, MIT OR
  Apache-2.0, with the third-party licences its COPYRIGHT names; GNU binutils' ld and dlltool
  GPL-3.0, run as programs; MinGW-w64's runtime under its own permissive licences), the Rust
  project's own builds from static.rust-lang.org, each pinned by the sha256 its channel file
  records and removed once Ralph is built; the pinned **Zig** 0.17.1 (MIT) as the C compiler of
  ring's C code and the assembler of dlltool's import libraries; and the 531 crates its Cargo.lock names, each
  crates.io's own .crate file pinned by the checksum the lock records, compiled into ralph.exe
  under their own open-source licences, listed with each crate in
  `adapters/ralph_orchestrator_adapter/crate-licences.jsonl` (MIT, Apache-2.0, BSD, ISC, Zlib,
  Unicode-3.0, MPL-2.0, CDLA-Permissive-2.0, BlueOak-1.0.0, WTFPL and the like). Haskap's own
  Windows stand-ins for the Unix parts of Rust's standard library, nix and Tokio that Ralph
  calls are in `adapters/ralph_orchestrator_adapter/windows/`, Haskap's licence.

**Gas City** v1.5.1 (https://github.com/gastownhall/gascity, commit
4f698fe2a7eefae49e545c5e38189f1b63fb9b39).

* MIT License, Copyright (c) 2026 Gas City Contributors. Run unmodified, as its release
  binary, which bundles its Gastown pack; its source is kept unmodified in
  catalog_upstream/gascity, and its adapter in adapters/gascity_adapter.
* **beads** v1.3.2 (https://github.com/gastownhall/beads): MIT, release binary.
* **Dolt** v2.7.3 (https://github.com/dolthub/dolt): Apache-2.0, DoltHub. Release binary.
* **tmux** 3.8a (ISC), **libevent** 2.1.13 (BSD-3-Clause), **ncurses** 6.6 (X11), **jq** 1.8.2
  (MIT), **Oniguruma** 6.9.10 (BSD-2-Clause) and **lsof** 4.99.7 (its own permissive licence):
  conda-forge's packages (listed under "conda-forge's packages"), downloaded at install, not
  redistributed.

**Android Skills** (https://github.com/android/skills) v1.0.24, commit
7f7b21730a605d112ca9f79b6e40105ce7b670ee.

* Apache License 2.0 (`LICENSE.txt`), Google LLC; its Kotlin samples and Perfetto's
  `trace_processor` script carry The Android Open Source Project's Apache-2.0 headers. Kept
  unmodified in catalog_upstream/android-skills (all 42 of its skills offered; android-cli
  drives the Android CLI pinned with the SDK).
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
    pygltflib (MIT or BSD), and uv (MIT or Apache-2.0);
  * its integrations' packages: netgen-mesher 6.2.2608 (LGPL-2.1-only); cad-ccx 2.23.0
    (CalculiX's ccx, GPL-2.0-only, with the libraries it loads under their own licences, as
    its metadata lists them), run as a separate program; trimesh 5.2.1 (MIT) with rtree (MIT)
    and networkx (BSD-3-Clause); mujoco-core and mujoco-studio 4.0.1 (Apache-2.0); coacd
    1.0.14 (MIT); and on Linux x86-64 and Apple silicon kicode, kicode-pcb and kicode-sch
    10.99.0.dev20261106 (GPL-3.0-or-later, KiCad's headless command line and KiPy), each run
    unmodified.
* OrcaSlicer 2.5.3 (AGPL-3.0, SoftFever and the OrcaSlicer contributors), its Linux AppImage
  downloaded unmodified from its GitHub release by sha256 at install and run as a separate
  program, not redistributed.
* An environment `cad run` makes on first need (render's bpy, Blender as a Python module,
  GPL-3.0-or-later) comes from PyPI as it runs, each package under its own licence.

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
* A video named by its address is downloaded with three programs, each fetched unmodified by its
  sha256 the first time and not redistributed: yt-dlp 2026.12.12's own build (The Unlicense; the
  parts it bundles under the licences its THIRD_PARTY_LICENSES.txt lists, so the build as a whole
  is under GPL-3.0-or-later), Deno 2.9.10 (MIT), and FFmpeg and FFprobe (GPL-3.0-or-later; the
  corresponding source named in SOURCE.txt beside them).

**claude-seo** (https://github.com/AgriciDaniel/claude-seo) v2.6.1, commit
2e40a5fa6220fc846fcc56d666831fd1315bedc7.

* MIT License, Copyright (c) 2026 agricidaniel. Its scripts and its seo-page skill are kept
  unmodified in catalog_upstream/claude-seo.
* Its scripts' packages are installed from PyPI by hash
  (adapters/claude_seo_adapter/requirements.lock), under their own licences: requests,
  trafilatura, htmldate, courlan, regex and tzdata (Apache-2.0); beautifulsoup4, urllib3,
  charset-normalizer, pytz and tzlocal (MIT); lxml, lxml-html-clean, babel, dateparser, idna
  and python-dateutil (BSD-3-Clause); jusText (BSD-2-Clause); certifi (MPL-2.0); tld
  (MPL-1.1, GPL-2.0 or LGPL-2.1-or-later, used under MPL-1.1); since its whole
  requirements.txt is installed, also Playwright 1.64.1 (Apache-2.0), WeasyPrint (BSD-3-Clause),
  matplotlib (its PSF-style licence), numpy, openpyxl (MIT), Pillow (MIT-CMU), PySocks (BSD),
  and Google's API, auth, Analytics Data and Ads clients (Apache-2.0), with their dependencies,
  each under its own licence.
* Its browser: the Chrome Headless Shell 156.0.8078.4 Playwright 1.64.1 pins (Chromium's
  BSD-3-Clause), downloaded unmodified at install, not redistributed.
* **banana-claude** (https://github.com/AgriciDaniel/banana-claude), its seo-image-gen
  extension, commit 08e329b37dae396fc869c10d3494c5950d1d61c2: MIT License, Copyright (c) 2026
  AgriciDaniel; its source archive downloaded unmodified at install by its sha256, not
  redistributed.

**AIDE ML** (https://github.com/WecoAI/aideml), v0.2.2, commit
6568c8bc27af51fe90ac83cdc87eb59512e4f527. MIT License, Copyright Weco AI. Run unmodified;
its source is fetched at install. Its environment's wheels are pinned by hash in
`adapters/aide_adapter/requirements.lock`, among them **PyTorch** 2.9.0, **torchvision** 0.24.0
and **torchaudio** 2.9.0 (BSD-3-Clause, © the PyTorch contributors; the PyTorch project's own
CPU-only builds, downloaded unmodified from download.pytorch.org at install) with sympy,
mpmath, networkx, Jinja2 and fsspec (BSD), filelock (Unlicense), **Streamlit** 1.40.2
(Apache-2.0, its web UI) and gym-notices 0.1.0 (MIT). Built from their PyPI source archives at
install, by sha256, unmodified (`adapters/aide_adapter/source-builds.txt`), not
redistributed: **bayespy** 0.6.2 (MIT, © 2011-2015 BayesPy developers), **truncnorm** 0.0.2
(MIT, © 2019 Jaakko Luttinen) and **gym** 0.26.2 (MIT, © 2016 OpenAI; its MuJoCo models'
notice in its LICENSE.md), with setuptools, wheel and setuptools-scm (MIT) as build
requirements.


## conda-forge's packages

Programs and libraries that catalog entries take from conda-forge (https://conda-forge.org), so
that they start on any Linux whatever its version. Each package is conda-forge's own unmodified
build, downloaded at install from https://conda.anaconda.org/conda-forge by its sha256 and not
redistributed; only the files a program loads are unpacked. Each package's licence files are in
the package, and the source it was built from is named, with its sha256, in its recipe
(https://github.com/conda-forge/<package>-feedstock).

_openmp_mutex 4.5, imath 3.2.3, libevent 2.1.13, libjxl 0.13.0, libogg 1.3.6, libopus 1.6.1,
libssh2 1.11.1, libuuid 2.42.4, libvorbis 1.3.7, libvpx 1.17.0, libwebp-base 1.6.0, libzip
1.12.1, openexr 3.5.5, pcre2 10.50, snappy 1.3.1, zstd 1.6.0 (BSD-3-Clause); alsa-lib 1.2.16.1,
ffmpeg 9.1.0, fribidi 1.0.18, gdk-pixbuf 2.44.8, keyutils 1.6.3, libglib 2.90.3, libintl 1.0,
libpango 1.58.3, librsvg 2.62.4, libudev 263, libudev1 263 (LGPL-2.1-or-later); aom 3.15.3,
leptonica 1.87.0, libarchive 3.8.12, libdav1d7 1.5.5, lz4-c 1.11.1, oniguruma 6.9.10, openh264
2.7.0, openjpeg 2.5.4, openjph 0.33.0, svt-av1 4.3.0 (BSD-2-Clause); bzip2 1.0.8 (bzip2-1.0.6);
cairo 1.18.6 (LGPL-2.1-only OR MPL-1.1); epoxy 1.5.10, fontconfig 2.18.4, giflib 6.1.3, icu
79.1, jq 1.8.2, krb5 1.22.5, lcms2 2.20, libbrotlicommon 1.2.1, libbrotlidec 1.2.1, libbrotlienc
1.2.1, libdeflate 1.27, libdrm 2.4.134, libexpat 2.11.0, libffi 3.7.0, libharfbuzz 15.2.0,
libnghttp2 1.72.0, libpsl 0.23.3, libva 2.24.1, libvpl 2.18.0, libxcb 1.17.0, libxml2 2.13.9,
libxml2-16 2.15.4, libxslt 1.1.45, pixman 0.46.4, wayland 1.26.0, xorg-libice 1.1.2, xorg-libsm
1.2.6, xorg-libx11 1.8.14, xorg-libxau 1.0.12, xorg-libxcomposite 0.4.7, xorg-libxcursor 1.2.3,
xorg-libxdamage 1.1.7, xorg-libxdmcp 1.1.5, xorg-libxext 1.3.7, xorg-libxfixes 6.0.2, xorg-libxi
1.8.4, xorg-libxinerama 1.1.6, xorg-libxrandr 1.5.5, xorg-libxrender 0.9.13, xorg-libxt 1.3.1,
xorg-libxxf86vm 1.1.7, xorg-xorgproto 2025.1, xorg-xtrans 1.6.0 (MIT); fftw 3.3.11, lzo 2.10,
poppler 26.12.0, valgrind 3.28.1, x265 3.5 (GPL-2.0-or-later); ghostscript 10.08.0
(AGPL-3.0-only); graphite2 1.3.15, gtk3 3.24.52, gts 0.7.6, libltdl 2.4.3a (LGPL-2.0-or-later);
graphviz 15.0.0 (EPL-1.0); imagemagick 7.1.2_31 (ImageMagick); jbig2enc 0.32, lerc 4.3.0,
openssl 3.6.5 and 4.1.1, qpdf 12.4.4, tesseract 5.5.6 (Apache-2.0); lame 4.1 (LGPL-2.0-only);
libcurl 8.24.0 (curl); libcxx 23.1.7, llvm-openmp 23.1.7 (Apache-2.0 WITH LLVM-exception);
libde265 1.1.3, libheif 1.23.7 (LGPL-3.0-or-later); libfreetype6 2.15.0 (GPL-2.0-only OR FTL);
libgcc 16.2.0, libgomp 16.2.0, libstdcxx 16.2.0 (GPL-3.0-only WITH GCC-exception-3.1); libgd
2.3.3 (GD); libgl 1.7.1, libgl-devel 1.7.1, libglvnd 1.7.1, libglx 1.7.1, libglx-devel 1.7.1
(LicenseRef-libglvnd); libhwy 1.4.0 (Apache-2.0 OR BSD-3-Clause); libiconv 1.18, libraw 0.22.3,
mpg123 1.34.1 (LGPL-2.1-only); libjpeg-turbo 3.2.2 (IJG AND BSD-3-Clause AND Zlib); liblzma
5.8.5 (0BSD); libpng 1.6.59 (zlib-acknowledgement); libsqlite 3.55.0 (blessing); libtiff 4.7.2
(HPND); libxkbcommon 1.13.3 (MIT AND MIT-open-group AND HPND AND HPND-sell-variant AND ISC);
libzlib 1.3.2 (Zlib); lsof 4.99.7 (lsof); make 4.4.1, pngquant 3.0.3 (GPL-3.0-or-later); ncurses
6.6 (X11 AND BSD-3-Clause); nspr 4.41, nss 3.118 (MPL-2.0); tmux 3.8a_ (ISC).

For Scientific Skills on Linux x86-64 (GNU Octave, R 4.5.3 with its packages, ExifTool and the
programs below, each with the libraries it loads), its own set, of the same kind:

dcm2niix 1.0.20261029, fontconfig 2.18.4, fontconfig 2.19.0, graphicsmagick 1.3.49, icu 78.3, icu
79.1, krb5 1.22.5, lcms2 2.20, libbrotlicommon 1.2.1, libbrotlidec 1.2.1, libdeflate 1.26,
libdeflate 1.27, libexpat 2.11.0, libffi 3.7.0, libharfbuzz 15.0.0, libharfbuzz 15.2.0, libnghttp2
1.72.0, libpsl 0.23.1, libpsl 0.23.3, libuv 1.52.1, libxcb 1.17.0, libxml2-16 2.15.4, pixman 0.46.4,
portaudio 19.7.0, r-askpass 1.2.1, r-bslib 0.12.0, r-cachem 1.1.0, r-cli 3.6.6, r-cpp11 0.5.5,
r-crayon 1.5.3, r-crosstalk 1.2.2, r-curl 8.3.0, r-dplyr 1.2.1, r-ellipsis 0.3.3, r-evaluate 1.0.5,
r-farver 2.1.2, r-fastdummies 1.7.6, r-fastmap 1.2.0, r-filelock 1.0.3, r-fontawesome 0.5.3, r-fs
2.1.0, r-generics 0.1.4, r-ggplot2 4.0.5, r-glue 1.8.1, r-gtable 0.3.6, r-here 1.0.2, r-htmlwidgets
1.6.4, r-httr 1.4.9, r-isoband 0.3.0, r-jquerylib 0.1.4, r-jsonlite 2.1.0, r-labeling 0.4.3, r-later
1.4.8, r-lifecycle 1.0.5, r-magrittr 2.0.5, r-memoise 2.0.1, r-munsell 0.5.1, r-openssl 2.6.0,
r-otel 0.3.0, r-patchwork 1.3.2, r-pkgconfig 2.0.3, r-plotly 4.12.1, r-plyr 1.8.9, r-promises 1.5.0,
r-purrr 1.2.2, r-r6 2.6.1, r-rappdirs 0.3.4, r-reshape2 1.4.5, r-rprojroot 2.1.2, r-s7 1.0.1, r-sass
0.5.0, r-scales 1.4.0, r-seurat 5.5.1, r-seuratobject 5.4.0, r-sitmo 2.0.2, r-sourcetools 0.1.7_2,
r-stringr 1.6.0, r-sys 3.4.3, r-tibble 3.3.1, r-tidyr 1.3.2, r-tidyselect 1.2.1, r-tinytex 0.60,
r-vctrs 0.7.4, r-viridislite 0.4.3, r-xfun 0.61, ripgrep 16.0.0, wayland 1.26.0, xorg-libice 1.1.2,
xorg-libsm 1.2.6, xorg-libx11 1.8.14, xorg-libxau 1.0.12, xorg-libxdmcp 1.1.5, xorg-libxext 1.3.7,
xorg-libxfixes 6.0.2, xorg-libxrender 0.9.13, xorg-libxt 1.3.1 (MIT); fftw 3.3.11, libspqr 4.3.4,
libumfpack 6.3.5, r-base 4.5.3, r-base64enc 0.1_6, r-bitops 1.1_0, r-cluster 2.1.8.3, r-codetools
0.2_20, r-deldir 2.0_4, r-digest 0.6.39, r-dotcall64 1.2, r-fansi 1.0.7, r-fitdistrplus 1.2_6, r-fnn
1.1.4.1, r-formatr 1.14, r-future.apply 1.21.0, r-goftest 1.2_3, r-gridextra 2.3.1, r-highr 0.12,
r-htmltools 0.5.9, r-httpuv 1.6.17, r-ica 1.0_3, r-igraph 2.3.4, r-knitr 1.53, r-lattice 0.23_1,
r-lmtest 0.9_40, r-mass 7.3_66, r-matrix 1.7_6, r-mime 0.13, r-nlme 3.1_170, r-rcpp 1.1.2,
r-rcppannoy 0.0.23, r-rcpptoml 0.2.3, r-remotes 2.5.0, r-rocr 1.0_12, r-snow 0.4_4, r-sp 2.2_3,
r-spatstat.data 3.1_9, r-spatstat.explore 3.8_2, r-spatstat.geom 3.8_2, r-spatstat.random 3.5_1,
r-spatstat.sparse 3.2_0, r-spatstat.univar 3.2_0, r-spatstat.utils 3.2_5, r-withr 3.0.3, r-zoo 1.9_0
(GPL-2.0-or-later); _openmp_mutex 4.5, arpack 3.9.1, hdf5 1.14.6, isa-l 2.32.1, libamd 3.3.3,
libblas 3.11.0, libcamd 3.3.3, libccolamd 3.3.4, libcolamd 3.3.4, libflac 1.5.0, liblapack 3.11.0,
libogg 1.3.6, libopenblas 0.3.34, libopus 1.6.1, libssh2 1.11.1, libsuitesparseconfig 7.10.1,
libuuid 2.42.4, libvorbis 1.3.7, libwebp-base 1.6.0, mafft 7.526, pcre 8.45, pcre2 10.49,
r-colorspace 2.1_3, r-yaml 2.3.12, sundials 7.9.0, zstd 1.5.7, zstd 1.6.0 (BSD-3-Clause); alsa-lib
1.2.16.1, fribidi 1.0.18, keyutils 1.6.3, libbtf 2.3.2, libcxsparse 4.4.1, libglib 2.90.3, libklu
2.3.5, libpango 1.58.2, libpango 1.58.3, libsndfile 1.2.2, r-future 1.83.0, r-globals 0.21.0,
r-listenv 1.2.0, r-parallelly 1.50.0 (LGPL-2.1-or-later); r-catools 1.18.5, r-ggrepel 0.9.8, r-irlba
2.4.1, r-lazyeval 0.2.3, r-leidenbase 0.1.36, r-miniui 0.1.2, r-pillar 1.11.1, r-rlang 1.3.0,
r-rmarkdown 2.33, r-sctransform 0.4.3, r-shiny 1.14.0, readline 8.3 (GPL-3.0-only); glpk 5.0, make
4.4.1, octave 11.3.0, r-progressr 1.2.0, r-rann 2.6.3, r-rcpphnsw 0.7.0, r-rcppprogress 0.4.2,
r-scattermore 1.2, r-uwot 0.2.5 (GPL-3.0-or-later); r-cowplot 1.2.0, r-fastmatch 1.1_8, r-gplots
3.3.0, r-gtools 3.9.5, r-hexbin 1.28.6, r-pbapply 1.7_4, r-pheatmap 1.0.13 (GPL-2.0-only); lerc
4.3.0, openssl 3.6.5, r-rcolorbrewer 1.1_3, r-reticulate 1.47.0, r-utf8 1.2.6 (Apache-2.0); libgcc
16.2.0, libgfortran5 16.2.0, libgomp 16.2.0, libstdcxx 16.2.0 (GPL-3.0-only WITH GCC-exception-3.1);
nspr 4.41, nss 3.118, r-data.table 1.18.6.1, r-rspectra 0.16_2 (MPL-2.0); libgl 1.7.1, libglvnd
1.7.1, libglx 1.7.1, libopengl 1.7.1 (LicenseRef-libglvnd); qt-main 5.15.15, r-futile.logger 1.4.9,
r-futile.options 1.0.1, r-lambda.r 1.2.6 (LGPL-3.0-only); fltk 1.3.10, graphite2 1.3.15, r-survival
3.8_12 (LGPL-2.0-or-later); libcurl 8.23.0, libcurl 8.24.0 (curl); libiconv 1.18, mpg123 1.34.1
(LGPL-2.1-only); libaec 1.1.8, r-commonmark 2.0.0 (BSD-2-Clause); r-biocmanager 1.30.28,
r-matrixstats 1.6.0 (Artistic-2.0); r-tensor 1.5.1, r-xtable 1.8_8 (GPL (>= 2)); libfreetype6 2.15.0
(GPL-2.0-only OR FTL); libjpeg-turbo 3.2.2 (IJG AND BSD-3-Clause AND Zlib); liblzma 5.8.5 (0BSD);
libpng 1.6.59 (zlib-acknowledgement); libtiff 4.7.2 (HPND); libzlib 1.3.2 (Zlib); bzip2 1.0.8
(bzip2-1.0.6); libhwy 1.3.0 (Apache-2.0 OR BSD-3-Clause); libsqlite 3.55.0 (blessing); ncurses 6.6
(X11 AND BSD-3-Clause); exiftool 13.71 (GPL-1.0-or-later); cairo 1.18.6 (LGPL-2.1-only or MPL-1.1);
gl2ps 1.4.3 (LGPL-2.0-or-later OR LicenseRef-GL2PS); gmp 6.3.0 (GPL-2.0-or-later OR
LGPL-3.0-or-later); gnuplot 6.0.5 (Gnuplot); lame 4.0 (LGPL-2.0-only); libcholmod 5.3.1
(LGPL-2.1-or-later AND GPL-2.0-or-later AND Apache-2.0); libgd 2.3.3 (GD); libglu 9.0.3 (SGI-B-2.0);
qhull 2020.2 (LicenseRef-Qhull); cairo 1.18.6 (LGPL-2.1-only OR MPL-1.1); r-abind 1.4_8 (LGPL (>=
2)); r-dqrng 0.3.2 (AGPL-3.0-only); r-ggridges 0.5.7 (GPL-2); r-kernsmooth 2.23_27 (Unlimited);
r-png 0.1_9 (GPL-2.0-only OR GPL-3.0-only); r-polyclip 1.10_7 (BSL-1.0); r-rtsne 0.17
(LicenseRef-FOSS AND LicenseRef-BSDLike); r-spam 2.11_4 (LGPL-2.0-only OR BSD-3-Clause); r-stringi
1.8.9 (FOSS); tk 8.6.13 (TCL).

And from Bioconda (https://bioconda.github.io), downloaded the same way from https://conda.anaconda.org/bioconda,
each recipe in https://github.com/bioconda/bioconda-recipes:

bioconductor-biobase 2.70.0, bioconductor-biocgenerics 0.56.0, bioconductor-delayedarray 0.36.1,
bioconductor-genomicranges 1.62.1, bioconductor-h5mread 1.2.1, bioconductor-hdf5array 1.38.0,
bioconductor-iranges 2.44.0, bioconductor-matrixgenerics 1.22.0, bioconductor-rhdf5 2.54.1,
bioconductor-rhdf5lib 1.32.0, bioconductor-s4arrays 1.10.1, bioconductor-s4vectors 0.48.1,
bioconductor-seqinfo 1.0.0, bioconductor-sparsearray 1.10.10, bioconductor-summarizedexperiment
1.40.0, bioconductor-xvector 0.50.0 (Artistic-2.0); bedtools 2.31.1, fastp 1.4.0, htslib 1.24,
samtools 1.24 (MIT); bioconductor-biocparallel 1.44.0, subread 2.1.1, trim-galore 2.7.0
(GPL-3.0-only); bioconductor-basilisk 1.22.0, bioconductor-dir.expiry 1.18.0,
bioconductor-singlecellexperiment 1.32.0 (GPL-3); fasttree 2.2.0, iqtree 3.1.4 (GPL-2.0-or-later);
star 2.7.11b, trimal 1.5.1 (GPL-3.0-or-later); blast 2.17.0 (NCBI-PD); fastqc 0.12.1 (GPL >=3);
salmon 2.8.0 (BSD-3-Clause); bioconductor-fgsea 1.36.2 (MIT + file LICENCE);
bioconductor-rhdf5filters 1.22.0 (BSD_2_clause + file LICENSE); bioconductor-zellkonverter 1.20.1
(MIT + file LICENSE).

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
  (`harness/haskap_agents/recall.py`, `langmem_work.py`); it gives LangMem no provider client: the summary is
  written by the conversation's own connection, and the search is keyword search (SQLite FTS5,
  BM25) in Haskap's own store, with no embedding model. LangSmith tracing is never turned on.
