// harness/platform/shared/native/src/entries/manifest.rs
// Purpose: The manifest every catalog entry's adapter ships (adapters/<id>_adapter/manifest.yaml): what each of
//   its parts holds and what each field means: what the upstream project is and where its pinned source lives,
//   how it is installed, what it takes and produces, how its model traffic reaches each kind of connection, and
//   how the adapter delivers each of Haskap's controls. What it is refused for beside its fields' types is
//   entries/manifest_checks.rs. Read files are held here, small, and Python is given what it looks at.
// Used by: harness/entries/manifest.py, through harness/platform/shared/native/src/lib.rs;
//   harness.custom_entries.kit, which shows this file to Haskap's agent as the schema itself.

use std::sync::Arc;

use pyo3::prelude::*;

use super::entry_graph::Graph;
use super::injection::Injection;
use super::manifest_checks as checks;
use super::signal_rules::Signals;
use crate::model::kinds::{Limits as Bounds, asked};
use crate::model::{
    Cx, Fields, How, Keyed, Kind, List, Loc, Map, OneOf, Range, Start, Str, Texts, Value,
};
use crate::{models, words};

words! {
    SourceKind: "git", "vendor-terms";
    Unpack: "tar.gz", "tar.xz", "tar.bz2", "tar.zst", "zip", "deb", "file", "gz", "nsis", "7z", "msi", "dmg";
    HubUnpack: "file";
    Gpu: "", "nvidia";
    Method: "pip-venv", "npm-ci", "binary", "release", "none";
    SourceUse: "package", "path";
    Workspace: "rw", "ro", "none", "";
    Web: "", "public";
    Protocol: "openai-chat", "openai-responses", "anthropic-messages", "litellm", "gemini", "none";
    Connections: "proxy", "native", "rehost", "unsupported";
    ModelsBy: "proxy-only", "native";
    Search: "none", "haskap";
    NetworkWeb: "none", "public";
    Target: "none", "app";
    Assembled: "linux-arm64", "linux-x64";
    CodeLanguage: "javascript";
    JailWorkspace: "rw", "ro", "none";
    Need: "display", "container", "gpu", "container-engine", "container-daemon", "browser", "service-stack", "machine-appliance";
    OptionalNeed: "container-daemon", "display";
    PlatformNeed: "display", "container", "gpu", "container-engine", "container-daemon", "browser", "service-stack";
    Signin: "", "claude-code";
    TerminalAgents: "claude-code", "codex", "gemini-cli", "opencode", "pi", "copilot-cli", "kimi-cli";
    ComputeGpu: "none", "optional", "required";
    Where: "local", "machine";
    Per: "run", "agent";
    Tier: "R0", "R1", "R2", "R3";
    PackLanguage: "python", "gdscript", "javascript";
    SigninHow: "window", "terminal";
    KeysOutside: "", "read", "full";
    Clients: "claude-code", "codex", "gemini-cli", "antigravity";
    RevisionKind: "model", "dataset";
    Holds: "huggingface-hub";
    EntryKind: "host-agent", "own-client", "skill-pack";
}

models! {
    in "harness.entries.manifest", by_name false;

    Upstream {
        repo: Str => checks::upstream_repo;
        commit: Str => checks::upstream_commit;
        tag: Str = "";
        licence: Str;
        licence_files: List<Str> = ("LICENSE");
        authors: Str = "";
        // "git" (a repository at a commit) or "vendor-terms": a vendor with no licensed repository
        // (a program published only as downloads), whose source record pins its terms instead
        // (harness.entries.upstream: repo is the terms' URL, no commit, tag the terms' date).
        kind: OneOf<SourceKind> = "git";
        // The pin the entry's Mac and Windows parts were made for (short_pin's form: the commit's
        // first 12 characters, or the tag when it has no commit): one for all of them, or
        // {platform: pin} where they differ. Whoever moves the pin on Linux leaves it as it is, so the
        // other systems step aside from the new version (EntryManifest.behind_on) until their parts
        // are looked at and scripts/other_systems.py records them. Every listed entry that names a Mac
        // or Windows says it (tests/platform/test_every_system.py); "" says nothing.
        other_systems: PinOrPins = "" => checks::other_systems;
    } + {
        // The pin in the short form other_systems records.
        #[getter]
        fn short_pin(slf: &Bound<'_, Self>) -> PyResult<String> {
            Ok(data::<super::Upstream>(slf)?.short_pin().into())
        }
    }

    Source {
        path: Str => checks::source_path;
    }

    // One pinned download of a release install: where the project publishes it, its sha256
    // (checked against the project's own published checksums or signature when it was pinned),
    // how it is unpacked and where it lands in the installation. Nothing downloaded is ever run
    // while installing.
    Download {
        url: Str => checks::download_url;
        sha256: Str => checks::download_sha;
        // "tar.gz", "tar.xz", "tar.bz2", "tar.zst" (a zstd-compressed tar, as MSYS2 publishes its
        //   Windows packages) and "zip": an archive unpacked into folder ``to`` ("" is the
        //   installation itself); "deb": a Debian package, its data archive unpacked the same
        //   way (its control files and scripts are never read or run); "file": kept as it is,
        //   at path ``to``; "gz": one gzip-compressed file, kept decompressed at path ``to`` (a
        //   project that publishes each file compressed, such as DuckDB's extensions); "nsis": a
        //   Windows installer (NSIS: the Tesseract and Ghostscript projects publish their Windows
        //   builds only so), its files unpacked into ``to`` by the pinned 7-Zip in Windows' sandbox,
        //   never run (harness.entries.install._un7zip), for a windows-* platform only; "7z": a 7z
        //   archive (ImageMagick publishes its portable Windows build only so), unpacked the same
        //   way, for a windows-* platform only; "msi": a Windows Installer package (The Document
        //   Foundation publishes LibreOffice for Windows only so), its files unpacked into ``to``
        //   under the folders it would install them in by the pinned lessmsi in Windows' sandbox,
        //   never installed and none of its actions run (harness.entries.install._unmsi), for a
        //   windows-* platform only; "dmg": a macOS disk image (LibreOffice and OrcaSlicer publish
        //   their Mac builds only so), opened read-only by macOS's own hdiutil and its files copied
        //   into ``to``, nothing in it run (harness.entries.install._undmg), for a darwin-*
        //   platform only.
        unpack: OneOf<Unpack>;
        to: Str = "";
        // An archive's leading folders left out when it is unpacked (its one top folder named
        //   by version and platform), so the program has the same path on every platform.
        strip: i64 = 0, ge 0, le 6;
        // Only these members of an archive are unpacked (paths as the archive names them,
        //   before ``strip``), for a download of which an entry uses a small part (one
        //   platform's export templates of an engine's all-platform bundle); () unpacks all.
        only: List<Str> = ();
        // Members of an archive that are left out (shell-style patterns on the member's path as the
        //   archive names it, before ``strip``; "*" matches across folders), for a download whose
        //   parts no feature of the entry uses (the Fortran and MLIR compilers in an LLVM release
        //   an entry uses for its C and C++ tools). Applied after ``only``; () leaves out nothing.
        skip: List<Str> = ();
        // A zip whose one member is the archive meant (a Python wheel carrying a build as a
        //   .tar.xz or .tar.gz, such as portable-ffmpeg-full's FFmpeg; a conda package, whose files
        //   are its pkg-….tar.zst): that member is what is
        //   unpacked into ``to``, ``strip`` and ``only`` naming its own members ("": the zip
        //   itself).
        member: Str = "";
        // A tar archive of Debian packages (a project that publishes its build as a set of .debs
        //   in one archive, such as LibreOffice's): each .deb member of the archive is unpacked as a
        //   "deb" download is (its data archive only, never its control files or scripts) into
        //   ``to``, ``strip`` and ``only`` naming the packages' own paths.
        debs: bool = false;
        // Its exact size in bytes, checked as it is downloaded (0: not pinned; the sha256 is).
        size: i64 = 0, ge 0;
        // Windows: each program and DLL it places that asks for a fixed address (a PE file whose
        //   header lacks DYNAMIC_BASE, its relocations kept) is marked to take the address Windows
        //   chooses for it instead, that bit of its header alone (harness.entries.pe_base). In an
        //   AppContainer, Haskap's jail, Windows loads such a file at a new address in every
        //   process; one it chooses is the same in each. An MSYS2 (Cygwin) program, whose fork
        //   copies the child's memory from its parent by address, can fork there only so (a pack's
        //   MSYS2 bash: sandbox.windows_msys). With ``only``, the files it names alone.
        shared_base: bool = false;
    }

    // A Python environment of an entry's own beside its main one (install.environments), for
    // what cannot share the main one: a package whose release needs another numpy or PyTorch, a
    // service's SDK pinned with its own stack, or a package published only as source. Built at
    // install time into envs/<name>/ of the installation (harness.entries.install
    // _environments_into): its lockfile's wheels only, each checked against its hash, then each
    // archive its ``builds`` names fetched by its sha256 and built into a wheel in a jail with no
    // network on the pinned Zig, CMake and Ninja (harness.entries.py_source_build), its build
    // requirements from ``build_requirements`` (wheels by hash, installed into a copy of the
    // environment used for the build only). Part of the pin (lock_sha256).
    // A set of pinned files an entry uses only when a run asks for it (a larger model, another
    // language's dictionary): fetched into Haskap's data store the first time a run asks (each
    // file checked against its sha256 and size, as install.data's are), never at install, and
    // laid out under its files' own names in a folder of its own (harness.entries.install
    // .optional_ready), read-only in the entry's jail. A file may be an archive (zip, tar.gz,
    // tar.xz: a dictionary its project publishes only as one archive), unpacked into its folder
    // ``to`` inside the set as install.data's archives are.
    // A file of a gated Hugging Face repository (one its publisher lets an account download only
    // once that account accepts its licence: Stable Audio 3 small-sfx), pinned by what the Hub shows
    // anyone of it at a commit: its path, its size and its git object id. A plain file's id is the
    // git blob sha1 of its content; a Git LFS file's is the blob sha1 of its LFS pointer, which names
    // the file's sha256, so the sha256 the Hub's API gives an account with access (its LFS metadata)
    // is checked against the pin before the file is fetched, and the file against that sha256
    // (harness.entries.install.fetch_optional, with the person's own token: OptionalData.account).
    HubFile {
        url: Str;
        to: Str;
        size: i64, ge 0;
        // The git object id the Hub's tree shows for it (40 hex).
        oid: Str;
        // Whether it is a Git LFS file (its oid is its pointer's).
        lfs: bool = false;
        unpack: OneOf<HubUnpack> = "file";
    }

    OptionalData {
        // What it adds, in plain words ("Qwen3-ASR 1.7B: more accurate speech recognition").
        why: Str;
        // Its files, each by its sha256; for a set fetched with the person's account (``account``),
        //   the gated repository's files by their git object ids (HubFile).
        files: List<DataFile>;
        // A skill pack's set its host's runs use without asking Haskap for it (a model its tools
        //   load from a folder pack.env names, "{optional:<name>}"): fetched before a run of the
        //   pack starts, the first time one may use it (harness.entries.run), a large one only once
        //   the person says yes on the run's page, then kept for every later run.
        first_use: bool = false;
        // "nvidia": used only on an NVIDIA GPU (a CUDA model's weights), so fetched only for a run
        //   given one; "" for any run.
        gpu: OneOf<Gpu> = "";
        // The terms the person accepts before it is fetched, for weights under a licence that is
        //   not free (a research-only or community licence), as its publisher words them: the
        //   licence's name and its address; "" for none. Asked with the download (first_use).
        terms: Str = "";
        // "<repo id>@<commit>": the set is that Hugging Face repo's snapshot at that commit, its
        //   files under their paths in the repo, so a pack's checkout (pack.checkout hub) lays it out
        //   as the Hub's own cache does (models--<org>--<name>/snapshots/<commit>/, refs/main), where
        //   a tool that loads the repo by its id finds it offline; "" for none.
        hub: Str = "";
        // The revision its tool loads the ``hub`` repo by, when that is a tag rather than main
        //   (SOMA-X's get_assets_dir: nvidia/soma-x at "v0.3.3"): the cache's refs/<it> names the
        //   commit instead of refs/main, as the Hub's own download of that revision leaves it;
        //   "main" for main.
        hub_ref: Str = "main";
        // Its files that are programs its tools run by their path (a project's bare binary:
        //   FBX2glTF), by their ``to``: each a read-only copy of the stored file that may be run
        //   (mode 0555), not a link to it.
        programs: List<Str> = ();
        // The account (harness.entries.accounts: "huggingface") whose token fetches a gated
        //   repository's files (HubFile, ``hub`` its repo and commit), only once the person has
        //   connected it and their account has accepted the repository's licence; "" for none.
        account: Str = "";
        // The platforms it is for (PLATFORMS), when its programs or the environment that uses it
        //   are for those alone: elsewhere it is neither asked about nor fetched; () for every one.
        platforms: List<Str> = ();
    }

    PyEnvironment {
        lockfile: Str;
        // Its Python version ("3.12"); "": the installation's own (install.python).
        python: Str = "";
        builds: Str = "";
        build_requirements: Str = "";
        // Folders of the installation first on its builds' PATH (a pinned JDK's javac and jar,
        //   which python-javabridge builds with: ["jdk/bin"]; a pinned GNU Make for a setup.py that
        //   runs `make`: ["make/usr/bin"]). A release's downloads are placed before its environments
        //   are built; the installation is then read-only in the builds' jail, where a builds
        //   line's --env value may name it as {install} (JAVA_HOME={install}/jdk).
        build_path: List<Str> = ();
        // Whether it is a layer over the main environment: each finds the other's packages after
        //   its own (a .pth file in each naming the other's site-packages, by a path relative to
        //   it), so its lockfile holds only what the main one lacks, compiled with the main
        //   lockfile as its constraints (a library's plugins beside the scientific stack), and the
        //   main `python3` imports them too. Its Python is the main one's.
        layered: bool = false;
        // Shared libraries its Python loads by their full path as it starts, before any package
        //   asks for them by name (a .pth file in it): for a package that loads a library by name
        //   from the system's library path, where the library is in fact the pinned interpreter's
        //   (tellurium's libroadrunner and libpython) or a wheel's (openslide-python and the
        //   openslide-bin wheel's libopenslide). Once loaded, the dynamic linker finds it by name.
        //   Each is "{prefix}/<path>" (the interpreter's own folder), "{site}/<path>" (the
        //   environment's site-packages) or, for one installed in place later (``gpu`` or
        //   ``with_data``), "{install}/<path>" (the installation's own folder: a library built at
        //   install, such as godogen's PortAudio without a PulseAudio backend, found by sounddevice
        //   by its soname ahead of the computer's). Nothing changes the library path itself.
        //   Linux's and macOS's alone: on Windows nothing is preloaded, as a package there loads its
        //   DLLs from its own folder or the interpreter's (openslide-python finds the openslide-bin
        //   wheel's itself, libroadrunner the interpreter's python3.dll).
        preload: List<Str> = ();
        // The platforms it is installed on (install.platform_key: "linux-x64", "linux-arm64",
        //   "darwin-arm64"...); () for every platform the entry runs on. For an optional part that
        //   can be built only where Haskap has a sandbox to build in (a package published as source
        //   alone, which macOS cannot build confined): elsewhere the entry installs and runs without
        //   it, and says so.
        platforms: List<Str> = ();
        // "nvidia": an environment for an NVIDIA GPU (CUDA builds of PyTorch or ONNX Runtime with
        //   NVIDIA's libraries, several GB, under NVIDIA's own licence): installed only on a
        //   computer that has one (harness.entries.install.nvidia_here), with the entry or, when
        //   the GPU comes later, by installing the entry again or on the first run that is given
        //   it (install.gpu_environment), into envs/<name> of the installation, marked when whole;
        //   never on a computer without one. A layered one is a layer over the main environment
        //   for its own Python only: the main one never finds its packages. "" for every other.
        gpu: OneOf<Gpu> = "";
        // The pinned CUDA build toolchain its builds use in place of Zig (config/cuda-toolchains
        //   .yaml, by its CUDA version: "11.7"; harness.entries.cuda_toolchain): conda-forge's GCC
        //   as their C and C++ compiler, for PyTorch's libstdc++, and NVIDIA's nvcc with the CUDA
        //   runtime and headers as CUDA_HOME, for a package whose setup.py compiles a CUDA
        //   extension (OpenFold). Prepared when the environment is built, so only for a GPU
        //   environment (gpu: nvidia) with builds, or one installed with an optional data set
        //   (with_data) whose source builds need GCC itself (Kimodo's MotionCorrection, whose
        //   headers define their inlining macro for GCC and MSVC alone); "" for Zig.
        cuda: Str = "";
        // The optional data set (install.optional_data) it is for, by name: a part of a tool
        //   collection the person accepts before it is fetched (godogen_assets, which has no
        //   licence). Not installed with the entry: installed once that set is here, by the first
        //   run after it is fetched or by installing the entry again (install.later_environment),
        //   into envs/<name>, marked when whole, as a GPU environment is (with ``gpu`` too, only
        //   where both are). "" for one installed with the entry.
        with_data: Str = "";
        // Whether its publisher serves only its newest file at the address ``builds`` pins
        //   (paperclip.gxl.ai/paperclip.whl): once that is no longer the pinned file, the entry is
        //   installed without this environment, and says so, rather than not at all.
        moving: bool = false;
    }

    // A program a release install builds from its pinned source, for a platform its project
    // publishes no build for (AFL++, published only as source; LÖVE on Linux ARM): the source is
    // one of the platform's downloads, unpacked into ``source`` (checked against its sha256 like
    // any other), built in place by ``steps`` inside a sandbox of its own with no network
    // (harness.entries.source_build), on pinned compilers and build tools only: the
    // installation's own folders named in ``path`` (a pack's pinned LLVM, Rust or Make), then
    // the pinned tools of config/toolchains.yaml named in ``toolchains`` (Zig as the C and C++
    // compiler, CMake, Ninja). The computer's own compilers are hidden from it. Its installation
    // folder is the sandbox's only writable place besides its scratch, seen at the path it
    // will have once installed, so what it records of its own place is right.
    NodeBuild {
        // The folder of the pinned upstream source copied (a web app's frontend).
        source: Str;
        // Where the copy lands in the installation, built there.
        to: Str;
        // The adapter's package-lock.json (its package.json beside it) its packages are installed
        //   from by npm ci on the pinned Node (integrity hashes checked, no install scripts, this
        //   platform's optional packages).
        lockfile: Str;
        // The npm run scripts that build it, in order, offline.
        run: List<Str>;
        // What it must have made, relative to ``to`` (its dist/), checked once it is built; its
        //   node_modules is removed then, so what it made is what stays.
        makes: List<Str>;
    }

    // A Bun project of its pinned source built at install (a release's bun_builds: gstack's compiled
    // browser, PDF and design tools): its folder copied into the installation, its packages
    // installed by the installation's own pinned Bun from the project's own bun.lock (bun install
    // --frozen-lockfile --ignore-scripts: every package checked against the lock's integrity hash,
    // the lock's own patches applied, no install script run), then each step run in the copy
    // offline (no registry, no proxy, no telemetry), and what it must make checked. Its
    // node_modules stays: the project runs from the copy. Upstream stays byte for byte; only the
    // copy is built (harness.entries.install._bun_builds).
    BunBuild {
        // What it builds, as the person reads it ("gstack's browser, PDF and design tools").
        name: Str;
        // The folder of the pinned source copied ("." for the whole repository).
        source: Str = ".";
        // Where the copy lands in the installation.
        to: Str;
        // The pinned Bun in the installation (one of its downloads), which installs and builds it.
        bun: Str;
        // The commands run in the copy, in order: a program on its PATH (the pinned Bun's folder,
        //   then /usr/bin and /bin) by name and its arguments; "{install}" is the installation
        //   being made, "{adapter}/<file>" a file of its adapter folder (Haskap's own shims it
        //   copies in), whose content is part of the pin.
        steps: List<List<Str>>;
        // The commands run after ``steps`` on one platform alone, by its platform_key (on Windows:
        //   gstack's Chrome wrapper compiled to a program, since Windows runs no #! script by its
        //   name); the same rules as ``steps``.
        platform_steps: Map<List<List<Str>>> = {};
        // What it must have made, paths in the installation, checked once it is built (on Windows a
        //   program Bun compiled is found with its .exe: harness.entries.install._bun_builds).
        makes: List<Str>;
        // Whether ``source`` is a folder of the installation itself (a pinned download's ``to``: a
        //   project of another repository, fetched by the sha256 of its source archive, such as
        //   gstack's gbrain), built where it is (``to`` the same folder), not of the pinned source.
        installed: bool = false;
    }

    Build {
        // What it builds, as the person reads it ("AFL++ 5.03c").
        name: Str;
        // The installation's folder holding its unpacked source (a download's ``to``), where
        //   ``steps`` run.
        source: Str;
        // Installation folders put first on its PATH, in order (its pinned compilers and tools).
        path: List<Str> = ();
        // Pinned tools of config/toolchains.yaml (harness.runtime.toolchains.PINNED_TOOLS) it
        //   builds with; "zig" gives cc, c++, ar and ranlib as the pinned Zig's, named by CC,
        //   CXX and AR; "ninja" is CMake's generator.
        toolchains: List<Str> = ();
        // Its build system's own documented settings ("{install}" is the installation, "{source}"
        //   its source folder), never where programs, packages or settings come from.
        env: Map<Str> = {};
        // The commands, in order, each a program found on its PATH and its arguments;
        //   "{install}" and "{source}" are filled in.
        steps: List<List<Str>>;
        // What it must have made (paths in the installation), checked once it is done.
        makes: List<Str>;
        // Files of its adapter folder (paths in it) the build is given, copied beside it into a
        //   folder its steps and env name as "{adapter}" (Haskap's own sources it builds with, such
        //   as Ralph Orchestrator's Windows stand-ins); their content is part of the pin.
        adapter_files: List<Str> = ();
    }

    // A licence the person reads and accepts in an entry's Setup before Haskap installs it (a
    // vendor's SDK licence that its own installer would make them accept): its title as the vendor
    // gives it, its text (a file of the entry's pinned source: its vendor terms record's text), and
    // that text's sha256, so what is accepted is exactly what is pinned and a changed licence is
    // asked again (harness.entries.licence_accept).
    Acceptance {
        title: Str;
        file: Str;
        sha256: Str;
    }

    Install {
        // "none": nothing to install, only for a skill pack (its skills are read from its
        //   pinned source; its host entry is installed on its own). Where ``platform_method`` names
        //   this computer's platform, its method there (``_here``).
        method: OneOf<Method>;
        // Its method on a platform where it is installed otherwise, by platform: a skill pack whose
        //   programs run on a pinned container image on Linux and are a release of its own on
        //   Windows (MLT: "none" with its image; on Windows, Shotcut's own build of melt, from
        //   ``release``) names that platform with its method there. Read when the manifest is read
        //   (``_here``): every platform is then named, the others with ``method`` as declared, and
        //   ``method`` is this computer's, so every reader of it (installing, sizes, the broker)
        //   sees this computer's. A release given this way names only platforms installed as one.
        platform_method: Map<OneOf<Method>> = {};
        // pip-venv and npm-ci: the hash-locked lockfile, relative to the adapter folder. A
        //   release may have one too (with ``python``): a Python environment of its own beside
        //   its downloads, built the same way (an MCP server a pack gives its host).
        lockfile: Str = "";
        python: Str = "";
        node: Str = "";
        // npm-ci: whether this platform's optional packages are installed too (npm ci without
        //   --omit=optional; each still checked against the lock's integrity hash, no install
        //   script run): a lock whose platform builds are optional packages, one per platform, as
        //   npm publishes native binaries (promptfoo's libsql and esbuild, the Codex binary
        //   @openai/codex runs). Off, as npm ci is run for every other entry.
        optional_packages: bool = false;
        // release: the project's own Node package lock (a package-lock.json in its pinned source,
        //   beside its package.json), installed with npm ci (every package checked against the
        //   lock's integrity hashes, no install scripts run) on the pinned Node into the
        //   installation's node/ folder: a render engine the project's own tools run.
        node_lockfile: Str = "";
        // pip-venv and release: Node packages its skills' scripts require (a pack whose
        //   instructions write Node scripts that require docx or pptxgenjs): a package-lock.json in
        //   the adapter folder (its package.json beside it), installed with npm ci on Haskap's
        //   pinned Node (every package checked against the lock's integrity hashes, no install
        //   scripts; this platform's optional packages, such as a prebuilt native module) into the
        //   installation's node-packages/ folder. Where the installation carries its own Node at
        //   node/bin/node, node/lib/node leads to those packages: Node's own global folder
        //   ($PREFIX/lib/node), so a script anywhere finds them with require().
        node_packages: Str = "";
        // pip-venv, release: web frontends of its pinned source built at install (NodeBuild): each folder
        //   copied into the installation, its packages installed from the adapter's hash-locked
        //   lockfile, its build scripts run offline, and only what they made kept.
        node_builds: List<Arc<NodeBuild>> = ();
        // binary: the config/toolchains.yaml entry whose pinned, hash-checked binary runs.
        toolchain: Str = "";
        // pip-venv: how the upstream source itself is used. "package": installed into the
        //   environment (its build backend must be in the lockfile; nothing is fetched to
        //   build it). "path": run from the read-only upstream folder on PYTHONPATH.
        source_use: OneOf<SourceUse> = "package";
        // pip-venv with source_use "path": the upstream folder recorded as the environment's own
        //   install of the project (a dist-info naming it in direct_url.json, as `uv sync` records an
        //   editable install), so a client that asks which environment installs its checkout (Hermes
        //   Agent's own package manager, before it installs an extra a tool asks for) finds this one.
        //   Nothing of the folder is built, copied or changed; part of the pin.
        record_source: bool = false;
        // npm-ci: npm run scripts the install runs, in order, to build the project's own
        //   compiled runtime from a copy of its pinned source (its devDependencies must be in
        //   the lockfile; the build runs offline, no install scripts, telemetry off). The copy
        //   with the build's output is the installation, so a project whose published build
        //   (dist/) is not in its source tree (e.g. a TypeScript package) runs from what it
        //   built. Empty: npm ci only, the dependencies and nothing built.
        build: List<Str> = ();
        // release: the project's own published build, by platform (PLATFORMS) and the
        //   program's path in the installation (the same on every platform).
        release: Map<Arc<Download>> = {};
        program: Str = "";
        // release: the program's path on a platform where its project lays it out otherwise (the
        //   editor of a Mac app is <App>.app/Contents/MacOS/<App>), by platform; ``program``
        //   everywhere else.
        programs: Map<Str> = {};
        // release, pip-venv and npm-ci: pinned files it needs on every platform (a rule set, a
        //   database snapshot, a model's weights, fonts), each fetched by URL from a pinned
        //   revision and checked against its sha256 (and size) into the installation; part of
        //   the pin, so a changed one is another installation.
        data: List<Arc<Download>> = ();
        // Pinned files it fetches only when a run asks for them, by name (OptionalData): not part
        //   of the installation's pin.
        optional_data: Map<Arc<OptionalData>> = {};
        // More pinned downloads for one platform only, beside its build (a helper program
        //   the project runs and would otherwise download itself, such as ripgrep); for a pip-venv
        //   or npm-ci entry, its per-platform data files (a browser, a Node), installed like its
        //   data, the platforms named being the ones it runs on.
        extra: Map<List<Arc<Download>>> = {};
        // release: programs built from their pinned source for one platform (Build), in order,
        //   after every download is placed; part of the pin.
        builds: Map<List<Arc<Build>>> = {};
        // release: Bun projects of its pinned source built at install on its own pinned Bun
        //   (BunBuild), after every download is placed and its builds are made; part of the pin.
        bun_builds: List<Arc<BunBuild>> = ();
        // Pinned tools of config/toolchains.yaml it needs (harness.runtime.toolchains.PINNED_TOOLS:
        //   computer use's desktop driver), installed with it for this machine and readable in its
        //   jail; its adapter puts them where it looks for them.
        toolchains: List<Str> = () => checks::install_tools;
        // A licence the person must accept before it is installed (Google's Android SDK licence
        //   agreement), shown in its Setup with an Accept button (harness.entries.licence_accept);
        //   None for one that asks nothing.
        accept: Option<Arc<Acceptance>> = None;
        // Emulators of its installation, by platform then machine ({"linux-arm64": {"x86_64":
        //   "x86-64/qemu-x86_64"}}): on that platform, a jail it is given to (its own, or the host's
        //   it is a pack, requirement or companion of) runs that machine's programs through it,
        //   registered in the jail's own binfmt_misc (harness.runtime.binfmt_jail), for a vendor
        //   that publishes its programs for that machine alone (Google's Android SDK for Linux
        //   x86-64). Each a pinned download of this platform.
        emulators: Map<Map<Str>> = {};
        // pip-venv and a release with a lockfile: more Python environments of its own, by name
        //   (PyEnvironment), each at envs/<name>/ of the installation.
        environments: Map<Arc<PyEnvironment>> = {};
        // pip-venv and a release with a lockfile: the packages its main environment needs that
        //   their projects publish only as source, as an environment's ``builds`` (and their build
        //   requirements' lockfile): built at install time in a jail with no network on the pinned
        //   Zig, CMake and Ninja (harness.entries.source_build), installed into the main
        //   environment.
        source_builds: Str = "";
        source_build_requirements: Str = "";
    } + {
        // Returns: The platforms it is a release on: those of its downloads, or of its builds when it downloads
        //   nothing (a program built on Haskap's own pinned tools alone).
        #[getter]
        fn release_platforms<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
            PyTuple::new(slf.py(), data::<super::Install>(slf)?.release_platforms())
        }

        // Returns: Its method on platform ``plat`` (``platform_method``'s, else ``method``).
        fn method_on(slf: &Bound<'_, Self>, plat: &str) -> PyResult<&'static str> {
            Ok(data::<super::Install>(slf)?.method_on(plat))
        }
    }

    Port {
        name: Str;
        kind: Str => checks::port_kind;
        required: bool = true;
        glob: Str = "";
    }

    // An entry point that can act as a check of a result or the run's working copy (a host
    // workflow's entry node with "check", harness.host.graph): ``findings`` names its output that
    // holds what it found, a SARIF 2.1.0 log (kind scan-findings), which decides the check by the
    // workflow's severity threshold (harness.checks.findings).
    PointCheck {
        findings: Str;
    }

    EntryPoint {
        id: Str;
        summary: Str = "";
        argv: List<Str> = ();
        shim: Str = "";
        // A skill pack's entry point: the id of the entry point of its host entry it runs as,
        // with the pack's skills offered (harness.entries.packs); its argv and shim are empty.
        uses: Str = "";
        inputs: List<Arc<Port>> = ();
        outputs: List<Arc<Port>>;
        // Its own working-copy mode where it differs from its entry's (sandbox.workspace): a
        // scanner's fix or format entry point ("rw": its change to a copy of the working copy is
        // its result) beside its read-only checks. "": its entry's.
        workspace: OneOf<Workspace> = "";
        // Whether it calls the run's model, where its entry does (models.protocol): False for one
        // that never does (a converter beside the entry point that describes pictures with the
        // model, a search beside the model-assisted one), so it is given no model grant and needs no
        // model chain; None: as its entry.
        model: Option<bool> = None;
        timeout_s: i64 = 3600, ge 10, le 604800;
        check: Option<Arc<PointCheck>> = None;
        // Whether it reads arbitrary public web pages itself where its entry does not (network.web
        // none): "public" for ZAP's intercepting proxy, which reaches whatever site the person's
        // own browser asks it for, or auto-editor's edit of a video its task names by its address,
        // through the run's same single way out by network.web's rules, every connection recorded;
        // a run of it that needs none of it has none (LaunchPlan.offline). On an entry point that
        // runs on a pack's host (uses), its host reads them too (agent_web). "": its entry's.
        web: OneOf<Web> = "";
        // Whether its launch plan may expose one loopback port of its jail to this computer for its
        // run (LaunchPlan.exposed_port; its entry has sandbox.preview, or it opens a terminal of its
        // own: the preview's bridge carries it in): ZAP's proxy port, which the person points their
        // own browser at; goose's server, for their editor.
        exposes: bool = false;
        // Whether it opens its project's own interactive terminal program for the person
        // (adapters/_shared/terminal.py): its page is this run's live preview, where they type in
        // it, so it works with them there and is not for a step nobody watches.
        terminal: bool = false;
        // A skill pack's own entry point (argv or shim, not uses): its project's own program, started
        // by the pack's runner.py with no host agent and no model (model: false), such as the page or
        // the terminal its project gives a person at work (Slidev's live editing). How it delivers
        // each control, as the pack's own ``controls`` say how its hosts do. {} for every other.
        controls: Map<Str> = {};
        // The most connections one run of this entry point takes, when fewer than its entry's
        // (models.max_connections): an orchestrator's entry point whose agents all run on one
        // connection (Ralph's build hats), with ``one_connection`` saying why in plain words. The
        // support rules refuse a second connection for it (harness.entries.support.second_refusal)
        // and its page says so. None: the entry's own.
        max_connections: Option<OneOrTwo> = None;
        one_connection: Str = "";
        // A long-lived service (a messaging gateway): Haskap runs it on its own, with no task and
        // under every control of a run, whenever what it needs is there, until the person turns it
        // off on its entry's page (harness.entries.services).
        service: bool = false;
        // A service's accounts (some of its entry's ``accounts``): it runs once at least one of them
        // is connected with who may use it chosen (harness.entries.accounts, a field that ``allows``),
        // with the ones connected; with none it waits and its page says what to connect. Empty: it
        // needs no account.
        service_accounts: List<Str> = ();
        // What a person calls the service ("messaging gateway"), for its page's words. "": its id.
        service_name: Str = "";
        // What the service lets the person do, as a sentence starts ("Messaging from your phone"),
        // for the catalog's quiet line of what that one feature needs ("Messaging from your phone
        // needs a Telegram bot, Discord bot or Slack app": harness.ui.catalog_needs). "": "Its
        // <service_name>".
        service_does: Str = "";
        // Whether it lets the person talk to the entry from another device through a chat service
        // (goose's Telegram gateway). It is left out of the entry, with the accounts only it uses,
        // while Haskap itself is not opened from another device (harness.runtime.remote_access.offered;
        // ``near``).
        from_afar: bool = false;
        // Started by Haskap when one of its entry's scheduled jobs (kept in its home) is due
        // (harness.entries.schedules), with no task, under every control of a run.
        scheduled: bool = false;
        // A skill pack's entry point's own brief (a file of its adapter folder), placed before the
        // task instead of the pack's (pack.brief): one pack whose entry points each set its engine
        // up differently (godogen's targets). "": the pack's.
        brief: Str = "";
        // The files input the person's Library files are when that input is not given (its
        // documents, sources, media, data: what it converts, renders, reads or analyses), as well
        // as its "library" input (harness.entries.run). "": the Library is only named in its task.
        library_as: Str = "";
        // Whether it builds an app with this Mac's Xcode and installs and drives it on the person's
        // iPhone or iPad plugged in (gstack's ios-qa, ios-fix and ios-design-review): a skill pack's
        // entry point that runs only on a Mac, natively (never in the Mac's Linux VM, which has no
        // Xcode and no USB device), its jail given Haskap's Apple device grants
        // (harness.platform.macos.macos_seatbelt.APPLE_DEVICES, harness.entries.broker._apple_device_mounts)
        // and not the public web its entry reads elsewhere (a Mac jail cannot be given that).
        // Refused anywhere else and on a machine (harness.entries.support.point_refusal).
        apple_devices: bool = false;
    }

    ModelEnv {
        base_url: Str = "";
        key: Str = "";
        model: Str = "";
    }

    // One tool route: a tool that reads the provider's address from ``base_url_env`` and its key
    // from ``key_env``, given the run's proxy address and a grant token of the run on
    // ``provider`` (the header of this module).
    ToolRoute {
        provider: Str;
        base_url_env: Str;
        key_env: Str;
        // On a run on the sign-in plan of this provider's own family (the Claude plan for
        // "anthropic", the ChatGPT plan for "openai": PLAN_FAMILY), its calls are answered by that
        // plan's own client, re-hosted (harness.entries.rehost) on a grant of the run like any
        // other, so a tool that needs that family's model works on the plan alone, never with the
        // host's own sign-in and never with a key in the jail. Off: such a run reaches the
        // provider's key connection, as on every other run.
        // "antigravity" (Google's, reached only through its own CLI, so always ``plan``): answered by
        // the person's own Antigravity CLI on every connection while it is signed in (Settings,
        // Models), and not set when it is not.
        plan: bool = false;
    }

    Models {
        protocol: OneOf<Protocol>;
        env: Arc<ModelEnv> = [ModelEnv];
        connections: Map<OneOf<Connections>> => checks::connections;
        // Its tools' own model calls, through the proxy on the run's grant (this module's header).
        tool_routes: List<Arc<ToolRoute>> = ();
        // Whether its own client can run the person's local model in its process, read from the
        // model's file (goose's own local inference: a task's "inference: goose" on the Local
        // connection): the models Haskap installed for the Local connection are then readable in
        // its jail, read-only. False for most.
        local_inference: bool = false;
        intercept: List<Str> = ();
        // How many connections one run of it may hold: 2 for an orchestrator whose agents may
        // come from two model families (each connection on a grant of its own, both on the run's
        // one budget: harness.entries.run); 1 for every other entry.
        max_connections: OneOrTwo = 1;
    }

    // A server an entry runs for a service of the person's to call into (manifest network.inbound):
    // where the account ``account`` is connected, it listens at the port its ``port_env`` names
    // (``port`` when it names none), on this computer's loopback, or at the address the
    // account's matching host variable (``port_env`` with _HOST for _PORT) names, as upstream binds
    // it there. ``entry_points`` names the ones that run it (none: every one does).
    InboundPort {
        account: Str;
        port_env: Str;
        port: i64;
        entry_points: List<Str> = ();
    } + {
        // The account's variable naming the address it listens at.
        #[getter]
        fn host_env(slf: &Bound<'_, Self>) -> PyResult<String> {
            let it = data::<super::InboundPort>(slf)?;
            let name = it.port_env.strip_suffix("_PORT").unwrap_or(&it.port_env);
            Ok(format!("{name}_HOST"))
        }
    }

    Network {
        models: OneOf<ModelsBy> = "proxy-only";
        // Whether it needs web search: "haskap" for Haskap's search service, reached on a grant
        // of its own through its one way out (a research entry's retriever); "none" for none.
        search: OneOf<Search> = "none";
        // With search: haskap, whether it does nothing without web search (Vane answers only from
        // the web), rather than working with fewer sources; said on its card's search line.
        search_required: bool = false;
        // Whether it reads web pages it names without searching: "haskap" for Haskap's fetch
        // alone (the search service's fetch, on a grant of its own that may not search,
        // harness.entries.search_service); search: haskap includes it. A skill pack's need is
        // its host's run's: the host agent is given Haskap's fetch as a tool.
        fetch: OneOf<Search> = "none";
        // Whether its model requests may ask the provider to search the web itself (OpenAI's
        // and Anthropic's web_search tools on the run's connection), each search recorded by
        // Haskap's proxy; refused otherwise.
        hosted_search: bool = false;
        // Whether it makes images: its requests to OpenAI's Images API (/images/generations,
        // /images/edits) go through Haskap's proxy on its grant, paid by the connection that makes
        // images (an OpenAI API key) whatever the run's text model is, reserved and charged inside
        // the run's spending limit (harness.runtime.images); its model requests may ask for the
        // provider's own image tool, charged the same way. For a skill pack, its host is given the
        // proxy as OpenAI's address for its tools (OPENAI_BASE_URL, OPENAI_API_KEY: the grant).
        images: bool = false;
        // Whether its own tools use Gemini's native API themselves (google-genai and the like:
        // generateContent, Google Search grounding, pictures and audio as material, speech, image
        // output): through Haskap's Gemini route on its grant, paid by the Gemini API key whatever
        // the run's text model is, reserved and charged inside the run's spending limit, its
        // searches counted and recorded (harness.runtime.gemini). Its tools find it at the proxy
        // (a tool route to "gemini", or its intercepted host).
        gemini: bool = false;
        // Whether it makes speech with OpenAI's voices: its requests to OpenAI's speech API
        // (/audio/speech) go through Haskap's proxy on its grant, paid by an OpenAI API key whatever
        // the run's text model is, reserved and charged inside the run's spending limit per
        // character or per second of audio (harness.runtime.speech).
        speech: bool = false;
        // Whether it has speech recognised through OpenRouter's speech-to-text API
        // (/audio/transcriptions: MAI-Transcribe and the like, its audio inline): through Haskap's
        // proxy on its grant (its tools find it at the proxy: its intercepted openrouter.ai), paid
        // by an OpenRouter API key whatever the run's text model is, reserved at the audio's length
        // and charged inside the run's spending limit (harness.runtime.transcription). Refused for
        // an entry that does not declare it.
        transcription: bool = false;
        // Whether it makes embeddings (an OpenAI-compatible client's /embeddings): its requests go
        // through Haskap's proxy on its grant (harness.runtime.embeddings): OpenAI's own embedding
        // models paid by an OpenAI API key, reserved and charged inside the run's spending limit;
        // any other case answered by Haskap's own embedding model on this computer, which is
        // installed with the entry. Refused for an entry that does not declare it.
        embeddings: bool = false;
        // The hosts the entry must reach itself (a vulnerability database, a package registry),
        // each on port 443 only, through the same single way out of its jail as the model proxy
        // (harness.entries.way_out): an allow-list of exactly these names.
        hosts: List<Str> = () => checks::hosts;
        // Of those hosts, the ones its own programs also ask over plain HTTP (a fixed http:// address
        // in their source: Academic Research Skills' arXiv client): port 80 too, at public addresses
        // only, within the run's web limit, each connection recorded (harness.entries.way_out).
        http_hosts: List<Str> = ();
        // Whether it reads arbitrary public web pages itself ("public": a link checker, a site
        // audit, a page's own assets), through the same single way out: any public address on
        // ports 80 and 443 only, by the rules of Haskap's fetch and the browser relay (private,
        // local, loopback, link-local and metadata addresses refused, each connection, so each
        // redirect, checked on its own), within the run's web limit, every connection recorded
        // (harness.entries.way_out). "none" (the default): only its hosts.
        web: OneOf<NetworkWeb> = "none";
        // The public-web connections one of its runs needs, when more than Haskap's usual limit
        // (harness.entries.run.WEB_LIMIT) would stop it before its work is done: AI-Scientist-v3
        // looks up a paper's references one by one. The run's limit, unless the person set one
        // (`--max-web`); at most harness.entries.run.MAX_WEB_LIMIT. None: the usual limit.
        web_connections: Option<i64> = None, ge 1, le 2000;
        // Whether it looks domains up with WHOIS itself (a scanner's domain-age rules), through the
        // same single way out: TCP port 43 only, to the addresses of WHOIS servers' names (a name
        // with a "whois" label: whois.iana.org, com.whois-servers.net, a registrar's whois.<name>)
        // its jail looked up through the gate, each look-up and connection recorded
        // (harness.entries.way_out). Its jail's network is then transparent (harness.runtime
        // .netjail), as a public-web entry's.
        whois: bool = false;
        // Whether it checks mail addresses itself (lychee's --include-mail: it asks each address's
        // mail server whether it takes the address, as SMTP does before a message, and sends
        // none), through the same single way out: a domain's MX look-up answered by the gate's own
        // resolver, then TCP port 25 only, to the addresses of the mail servers those look-ups
        // named, each look-up and connection recorded (harness.entries.way_out). Its jail's network
        // is then transparent (harness.platform.linux.netjail), as a public-web entry's.
        mail: bool = false;
        // Whether it scans a target web application the person owns ("app": a vulnerability
        // scanner, a penetration tester), through the same single way out: exactly the target
        // address the person provides and confirms, any port, private/local addresses allowed
        // (the person's own dev server), every connection recorded (harness.entries.way_out).
        // "none" (the default): no target. The target URL is taken from the run's "target" input.
        target: OneOf<Target> = "none";
        // The ports of this computer's loopback where its project's own local servers listen, by
        // the address its code names (VideoLingo's GPT-SoVITS API on 127.0.0.1:9880), one of which a
        // run reaches when its task picks that service (LaunchPlan.local_port), through the same
        // single way out, every connection recorded. () (the default): none.
        local_ports: List<i64> = () => checks::local_ports;
        // The person's own service hosts its accounts name, by the account variable that holds the
        // host (Hermes Agent's EMAIL_IMAP_HOST, IRC_SERVER), and the ports each may be reached on
        // (993; 6697, 6667): its way out reaches exactly those hosts on those ports (their names
        // looked up through it, each connection recorded), only where the person connected the
        // account. A variable ending in KUBECONFIG holds a Kubernetes sign-in file: each API server
        // it names, on its own port. {} (the default): none.
        account_ports: Map<List<i64>> = {} => checks::account_ports;
        // The same for servers of the person's own that only its sender reaches (its adapter's sender.py,
        // harness.entries.senders), once the person has said yes to what is sent there: Docling's
        // Docling Serve (DOCLING_SERVICE_URL). A run's jail never does. {} (the default): none.
        sender_account_ports: Map<List<i64>> = {} => checks::account_ports;
        // The servers it runs for the person's own services to call into (Hermes Agent's webhook
        // platforms: BlueBubbles posts each iMessage to its webhook, LINE, Teams and WhatsApp Cloud
        // to theirs), each where one of its accounts is connected: listened for on this computer
        // at the port the account names (or the default upstream gives) and carried into the jail,
        // to its server on its own loopback there (harness.entries.inbound). () (the default): none.
        inbound: List<Arc<InboundPort>> = ();
        // Hosts only its sender reaches (its adapter's sender.py, harness.entries.senders), and the
        // TCP ports it reaches them on, when they are not on 443: where VHS's `vhs publish` uploads
        // a recording by SSH, on the person's yes, from a jail of its own. A run's jail never does.
        // {} (the default): none.
        sender_ports: Map<List<i64>> = {} => checks::sender_ports;
        // Whether it reaches hosts named by the run's own inputs (the remote MCP servers the person
        // or the plan gives GPT Researcher: its adapter's LaunchPlan.hosts), through the same single
        // way out: exactly those hosts, each on port 443 only, never a model provider's, recorded
        // with the run (adapter_control hosts_allowed) and each connection counted
        // (harness.entries.run). False (the default): only its own hosts.
        input_hosts: bool = false;
        // Hosts it reaches only when the person asks for them in the run's task (a "remote tests:
        // on" line, harness.entries.run.REMOTE_ASKED: promptfoo MCP's remote test data, which its
        // evaluations name only as they run), with input_hosts, for that run alone, recorded:
        // {"": hosts any such run reaches, <account id of its manifest>: hosts reached only while
        // that account is connected, a host being "{VARIABLE}" too: the one that account's setting
        // names (a site's address, SHAREPOINT_BASE_URL; a connection string's Blob service host,
        // AZURE_STORAGE_CONNECTION_STRING: harness.entries.run._account_host), or one of the host
        // patterns Haskap vetted for a service whose host only what it reads names as it runs
        // (way_out.REQUEST_PATTERNS: an Azure blob's storage account, *.blob.core.windows.net)};
        // a host's patterns (way_out.INPUT_PATTERNS) beside it. {} (the default): none.
        on_request: Map<List<Str>> = {} => checks::on_request;
    }

    // The container image an entry that needs a container runs in (harness.runtime.container):
    // ``ref`` is the registry and repository (no tag), ``digest`` the sha256 of its image index
    // or of its Linux manifest, which pins every layer by its own sha256. ``tag`` is only shown
    // to people; the digest is what is pulled.
    Image {
        r#ref: Str => checks::image_ref;
        digest: Str => checks::image_digest;
        tag: Str = "";
        // Where its project publishes no build for a platform: the lock of the image Haskap
        // assembles there in its place ({platform: lock file, relative to Haskap's own folder}: a
        // pinned Debian base image and Debian's packages at one snapshot, harness.runtime.deb_image),
        // kept under this image's digest, so the entry's tools run on it unchanged.
        assembled: Keyed<OneOf<Assembled>, Str> = () => checks::image_assembled;
    }

    // One step of a skill pack's service stack (ServiceStack): a program of one of its pinned
    // images, started by Haskap in a container of its own on the stack's private network
    // (harness.runtime.service_stack). A service keeps running until the stack is torn down and
    // is ready when its loopback ``port`` accepts (or when ``ready_file`` appears in the run's
    // state folder); a job (``job``) runs to its end and must exit 0.
    StackStep {
        name: Str;
        // The ref of one of the stack's images.
        image: Str;
        // The program and its arguments, as the image has them (its own entrypoint first when it
        //   needs one).
        argv: List<Str>;
        // The user it runs as in its container (the image's own user: PostgreSQL refuses to run
        //   as root); every file of its image is its own there.
        user: i64 = 0;
        workdir: Str = "/";
        // Its own documented settings: never where programs or libraries are found, nothing of
        //   Haskap's, and every address in them its stack's own loopback. "{secret}" is filled
        //   with a random secret made for the run.
        env: Map<Str> = {};
        // A service: ready when 127.0.0.1:port accepts in its stack (1024 or above), or when
        //   ``ready_file`` (a plain file name) appears in the run's state folder.
        port: i64 = 0;
        ready_file: Str = "";
        job: bool = false;
        // How long it may take to be ready (a service) or to finish (a job).
        timeout_s: i64 = 120, ge 1, le 1800;
        // Folders of its adapter bound read-only, by the path inside its container.
        mounts: Map<Str> = {};
        // Where the run's state folder (what its steps hand on, such as a token) is bound
        //   writable in its container, or "" for none.
        state: Str = "";
        // Where the run's outputs folder is bound writable in its container: only for a job run
        //   at the stack's end (ServiceStack.end), or "" for none.
        outputs: Str = "";
        // Folders of the stack's own, made empty for the run and shared by the steps that name
        //   them (a compose file's named volumes: the files Penpot's backend stores and its
        //   frontend serves), by the path inside its container: {path: volume name}.
        volumes: Map<Str> = {};
    }

    // The MCP server of a service stack its host is given (Penpot's): its Streamable HTTP
    // endpoint on a service's port, reached only through Haskap's gate outside the host's jail
    // (harness.entries.stack_gate), which lets through only ``tools``, shows each call of a
    // ``code_tools`` tool to Haskap's command check first (as the language it is), and adds the
    // token the stack's setup left in the state folder (``token_file``) as the query parameter
    // ``token_param``, so the host never holds it.
    StackMcp {
        name: Str;
        port: i64;
        path: Str = "/mcp";
        token_file: Str = "";
        token_param: Str = "";
        tools: List<Str>;
        code_tools: Map<Str> = {};
        code_language: OneOf<CodeLanguage> = "javascript";
    }

    // A skill pack's service stack (sandbox.needs "service-stack"): services of its pinned
    // images (Penpot's frontend, backend, exporter and MCP server, PostgreSQL and Valkey), each
    // in a container of its own, started by Haskap for one run on a private network that only
    // they share (loopback alone: nothing on it reaches anywhere else), all held together to
    // ``memory_mb``, and torn down when the run ends (harness.runtime.service_stack). ``steps``
    // run in order (each service ready before the next step); ``end`` are jobs run before the
    // stack is torn down (exporting what was made into the run's outputs folder). Only on this
    // computer so far.
    ServiceStack {
        images: List<Arc<Image>>;
        memory_mb: i64, ge 256, le 16384;
        steps: List<Arc<StackStep>>;
        end: List<Arc<StackStep>> = ();
        mcp: Option<Arc<StackMcp>> = None;
        // Whether its services reach the hosts its manifest names (network.hosts) on port 443,
        // through the run's one way out (a gate that looks up and connects only those, recording
        // each connection: harness.runtime.service_stack, harness.entries.way_out); False: its
        // network reaches nowhere.
        egress: bool = false;
    }

    Appliance {
        // An entry's appliance (sandbox.needs "machine-appliance"): a multi-container application its
        // launcher brings up and drives on a machine's OWN container daemon (real rootful Docker, which
        // gives each container its own user), rather than on Haskap's single-UID daemon here. For an
        // upstream project whose containers run as several non-root users (a database that drops to its
        // own user, workers that run as an unprivileged uid), which Haskap's one-UID daemon cannot give.
        // The machine (a disposable instance Haskap places it on, harness.machines) is the sandbox
        // boundary; Haskap binds that machine's daemon socket into the entry's jail there and pulls and
        // verifies every image named here, by digest, on it before the launcher runs — the launcher
        // brings up nothing this does not name.
        images: List<Arc<Image>>;
        // Optional images the launcher brings up only for a run that asks for them (ARTEX's Ghidra
        // reverse-engineering sidecar, its `test-binaries` entry point): off in the upstream project's
        // default deployment and here, so the machine's agent does not pull them with ``images`` on
        // every run -- the launcher pulls one by digest on the machine's own Docker when the run enables
        // it. Recorded here so every image the appliance can run is pinned and audited, as ``images``
        // are.
        optional_images: List<Arc<Image>> = ();
        // Whether its containers reach the hosts network.hosts names (and a confirmed target app)
        // through the run's one way out, so Haskap sees and limits what they reach; False: no way out.
        egress: bool = false;
    }

    Sandbox {
        workspace: OneOf<JailWorkspace> = "rw";
        // What else its sandbox must have (harness.entries.needs): "display", a virtual X
        // display of its own; "container", its image (``image``) as the jail's root
        // filesystem; "gpu", the GPU's device nodes (the same as compute.gpu "required");
        // "browser", a browser in a jail of its own, reached only through Haskap's relay on its
        // control channel (``browser``; harness.runtime.browser_relay); "service-stack", a
        // skill pack's stack of services on its pinned images (``stack``); "container-daemon", a
        // real container daemon for the containers its skills build and run (the pinned rootless
        // Podman in a sandbox of its own, with the Docker CLI and kind: harness.runtime
        // .podman_engine).
        // "machine-appliance", a multi-container application its launcher brings up and drives on a
        // machine's own real Docker (``appliance``; harness.entries.remote): for an upstream project
        // whose containers run as several non-root users, which Haskap's single-UID daemon cannot give.
        needs: List<OneOf<Need>> = ();
        // What its sandbox is given where this computer can give it, and its run goes on without
        // where it cannot (a pack whose few skills run containers: Scientific Skills' QIIME 2 and
        // CellProfiler; a testing tool whose browsers may also be shown: Playwright Test): the
        // container daemon and a virtual display so far. Never refuses a run or a connection.
        optional_needs: List<OneOf<OptionalNeed>> = ();
        // Its needs on a platform it names (install.platform_key), in place of ``needs`` there: an
        // entry that starts containers on Linux and runs natively on pinned builds of its own on
        // Windows (OWASP ZAP: its Docker image on Linux, its own release on a pinned Java on
        // Windows, from install.extra) names that platform with what it needs there ([] for
        // nothing). Read when the manifest is read on that platform (``_here``), so every check of
        // its needs (support, the broker, installing) sees this computer's; the engine images go
        // with the container engine where that need is left out.
        platform_needs: Map<List<OneOf<PlatformNeed>>> = {};
        // The pinned browser an entry that needs one is given (Chrome Headless Shell), as a path
        // inside its installation; only with that need. "": the browser Haskap pins for its relay on
        // every platform (config/toolchains.yaml relay_browser), installed with the entry.
        browser: Str = "";
        // The plan sign-in an entry that is the plan's own client keeps in its sandbox when it
        // runs on that plan natively: "claude-code" is Claude Code's own configuration folder
        // (its sign-in, which Haskap never reads), bound read-write by the broker, which names
        // the folder itself.
        signin: OneOf<Signin> = "";
        // Whether the servers it starts on loopback inside its jail (a dev server, a live-edit
        // server with its picker) may be opened by the person in their browser while it runs: a
        // bridge in its jail (adapters/_shared/injail/preview_bridge.py) lists the ports listening
        // there, and Haskap serves the one the person opens on the same port of this computer,
        // only to a browser holding the short-lived address a signed-in request made for it
        // (harness.ui.previews). On this computer only. For a skill pack, its host's run.
        preview: bool = false;
        // Whether it keeps a home of its own across its runs (an agent that grows with use: what
        // it learns, its memory and the skills it writes), held by Haskap under its data root
        // (harness.entries.homes), bound read-write by the broker, which names the folder itself.
        home: bool = false;
        // Of a custom entry's home, what the runs on every project share: folders in it (a model it
        // downloaded, a cache), or "." for all of it. With an account among its own, each project has
        // the rest to itself (harness.entries.project_homes); without one all of it is every project's.
        // A run on any project can change what is shared, and a run on any other reads it then: name
        // no folder here whose files say where a key is sent, or which hold a program it starts.
        // "." is also for an adapter that keeps the projects apart in its home itself.
        shared_home: List<Str> = ();
        // Windows only: its programs make named pipes by names of their own (a terminal's, those a
        // runtime makes for what it starts), which a Windows sandbox refuses outside
        // \\.\pipe\LOCAL\: each such name is then the sandbox's own pipe of that name, for every
        // program of its jail, and no program is changed (harness.platform.windows.windows_sandbox
        // .new_pipe_names). For a skill pack, its host's run. Other systems ignore it.
        windows_pipes: bool = false;
        // Windows only: its programs list every folder above where they run (esbuild, as each Vite
        // build does, looking for node_modules and package.json), which a Windows sandbox lets
        // them look at but not list: each such folder is then listed as an empty one, as on
        // Linux the folders above a jail's mounts hold nothing but the way down, and no program
        // is changed (harness.platform.windows.windows_jail WinJail.lists_above). For a skill pack, its
        // host's run. Other systems ignore it.
        windows_lists_above: bool = false;
        // Windows only: its programs include MSYS2's (a pack's pinned bash, for hook scripts
        // BusyBox's shell cannot run), whose runtime makes the folders of its named objects and its
        // pipes by names a Windows sandbox refuses: each is then made the sandbox's own, and no
        // program is changed (harness.platform.windows.windows_msys_names). For a skill pack, its host's run.
        // Other systems ignore it.
        windows_msys: bool = false;
        // Windows only: its programs reach the public web themselves and take no proxy setting
        // (SteamCMD: its own update downloads and its Steam connections), which a Windows sandbox,
        // whose only way out is Haskap's proxy, would leave with no network at all: their name
        // look-ups and their connections to ports 80 and 443 are carried to the way out's gate by the
        // launch's debugger (harness.platform.windows.windows_mail_calls), as a Linux jail's transparent way
        // out carries them, and the gate decides on each by its rules for the public web (network.web:
        // public, which it needs) and records it. For a skill pack, its host's run. Other systems
        // ignore it.
        windows_web_calls: bool = false;
        // The host agents an orchestrator drives in a terminal (interactively, in tmux panes:
        // adapters/_shared/host_agents.py ``interactive``). "codex": Codex's terminal, which
        // runs only with Haskap's checked shell as the jail's login shell (LaunchPlan
        // .login_shell), here and on a machine;
        // "gemini-cli", "opencode", "pi": their terminals, every shell command (their "!" modes'
        // too) checked by Haskap's hook, plugin or extension, or the terminal's checked shell;
        // "copilot-cli", "kimi-cli": their terminals, their shell modes through the checked shell.
        terminal_agents: List<OneOf<TerminalAgents>> = ();
        // The pinned image of an entry that needs a container; only with that need.
        image: Option<Arc<Image>> = None;
        // The images an entry that starts containers of its own (sandbox.needs
        // "container-engine") may run, each pinned by digest: Haskap serves the entry a
        // Docker-compatible socket (harness.runtime.container_engine) that starts only these, as
        // Haskap's own container sandboxes. Only with that need.
        engine_images: List<Arc<Image>> = ();
        // A skill pack's service stack (sandbox.needs "service-stack"); only with that need.
        stack: Option<Arc<ServiceStack>> = None;
        // An entry's appliance on a machine's own Docker (sandbox.needs "machine-appliance"); only
        // with that need.
        appliance: Option<Arc<Appliance>> = None;
    }

    Compute {
        local: bool = true;
        // Whether it runs on a machine: in an Incus instance there, with the same controls
        // (harness.machines.placement).
        machine: bool = false;
        // Whether its jail is given this computer's GPU device nodes: "optional" when there are
        // any, "required" refused without one (sandbox.needs "gpu" is the same as "required").
        gpu: OneOf<ComputeGpu> = "none";
        memory_mb: i64 = 2048, ge 128;
        // The most processes and threads its whole jail may have at once (cgroup pids.max), or
        // None for no limit of its own. With it, the jail runs in a systemd user scope of its own
        // held to this and to memory_mb (harness.runtime.memory_limit), as a container entry's
        // does: a fork loop inside it stops there. An orchestrator that starts many programs (Gas
        // Town's town) declares one.
        max_tasks: Option<i64> = None, ge 16;
        // The computers it runs on (PLATFORMS), when fewer than its installation's: an entry
        // installed the same way everywhere (npm-ci, pip-venv) whose pinned files are one
        // platform's builds (promptfoo's libsql and esbuild, Chrome Headless Shell for Linux
        // x86-64). A release entry runs on the platforms it has a build for, which this may only
        // narrow. () for every platform its installation covers. The support rules refuse any
        // other (harness.entries.support), and its page says where it runs.
        platforms: List<Str> = () => checks::compute_platforms;
    }

    // One cell of an entry's support matrix (a connection on a compute) its adapter does not
    // support on purpose, with the plain reason its page shows: the only way a cell may be
    // unsupported (tests/entries/test_contract.py holds every listed entry to every other cell,
    // and refuses an exception the adapter would in fact support). The support rules refuse it
    // with this reason (harness.entries.support).
    SupportException {
        connection: Str;
        compute: List<OneOf<Where>> = ("local", "machine");
        reason: Str;
    }

    // A run modifier (harness.host.modifiers) its adapter does not honour on purpose, on every
    // connection or one (``connection``), with the plain reason its page shows: the only way one
    // may be refused for an entry beside what does not apply to it (a model for an entry that calls
    // none).
    ModifierException {
        modifier: Str;
        connection: Str = "";
        reason: Str;
    }

    ModifierSupport {
        exceptions: List<Arc<ModifierException>> = ();
    }

    // The model requests its adapter recommends for one run (harness.runtime.request_limit): the
    // number used while the person leaves the limit at Recommended, never a cap on what they choose.
    // ``per`` "agent": an orchestrator that gives the number to each of its agents' sessions, with
    // no total of its own. An entry without ``limits`` has no recommended limit of requests.
    Limits {
        requests: i64, ge 1, le 1000000, strict 1;
        per: OneOf<Per> = "run";
    }

    Risk {
        tier: OneOf<Tier> = "R0";
        reasons: List<Str> = ();
        // What the person confirms, in their own words, before each run of a dual-use entry
        // starts ("I'm allowed to analyse the file I give it"): a plan or run that uses it waits
        // until they tick it for that run (harness.ui.plan_runs, harness.ui.host_runs.start_form),
        // and nothing of Haskap's ever confirms it for them. "" for an entry that asks none.
        confirm: Str = "";
    }

    // How an entry uses one of the third-party accounts it declares (``accounts``): needed for
    // its main work (``required``, ``why`` the feature it needs it for), or optional (``why``
    // what connecting it adds). An account left out of ``account_use`` is optional, and its
    // own description (harness.entries.accounts.Account.what) says what it adds.
    AccountUse {
        required: bool = false;
        why: Str = "";
    }

    // Programs of the person's own an entry uses where they are installed, never needs (REA's
    // Ghidra, IDA, JADX, Binwalk, TShark): their names, what works without them, and how to add
    // them, said on its card's "Works best with" line.
    OptionalTools {
        names: List<Str>;
        without: Str;
        how: Str;
    }

    Tests {
        offline: List<Str> = ();
        live: List<Str> = ();
    }

    // One skill a pack offers: a folder of its pinned source holding a SKILL.md (the Agent
    // Skills format), unmodified.
    PackSkill {
        // The skill's name: its SKILL.md's ``name``, which hosts show and call it by.
        name: Str => checks::skill_name;
        // Its folder, relative to the pack's source ("." for a repository that is one skill).
        path: Str => checks::skill_path;
        // What the skill may do, by the tiers of an entry's risk: R0 only instructions and the
        // files it writes; R1 it also runs scripts it bundles (each command checked first); R2 it
        // also reaches a service with the person's account or key (its pack's accounts, through
        // Haskap's one way out); R3 it acts in the real world (publishes, orders, posts). Every
        // skill is offered with all it does; its tier says how far it reaches, and its pack's
        // risk tier covers its riskiest skill.
        risk: OneOf<Tier> = "R0";
        // What of the skill does not work in the sandbox (an optional deploy step), in plain words.
        note: Str = "";
        // The listed entry whose pinned source ``path`` is in, when not this pack's own ("" for
        //   its own): one of its pack.companions, whose skill it offers unmodified at that entry's
        //   pin and under its licence (Scientific Writer's docx, pdf, pptx and xlsx, which its
        //   upstream bundles, from Anthropic Skills, which publishes them under Apache-2.0),
        //   offered in a run where that companion is installed, its programs given with it
        //   (harness.entries.packs.skill_root).
        source: Str = "";
        // The part of its entry under a licence that is not free whose source ``path`` is in, when
        //   not the entry's own ("" for its own): one of its manifest's ``nonfree_parts``
        //   (NonFreePart), kept apart in nonfree_upstream/<entry id>/<part> (Scientific Skills'
        //   rowan, what-if-oracle and deepspot-m).
        part: Str = "";
        // The platforms it is offered on (PLATFORMS), when not every platform its entry runs on: a
        //   skill whose packages, programs or images are published or built for those alone
        //   (Scientific Skills' deeptools, whose pyBigWig has no Linux arm64 wheel). Elsewhere its
        //   entry installs and runs without it, and its page says so
        //   (harness.entries.packs.offered_here, platform_skills). () for every platform.
        platforms: List<Str> = () => checks::skill_platforms;
    }

    // A part of a free entry's project under a licence that is not free (Scientific Skills' rowan
    // skill, under Rowan's terms; what-if-oracle, CC BY-NC-SA 4.0; deepspot-m, PolyForm
    // Noncommercial): one entry for one project, its part's source kept apart as Debian keeps its
    // non-free area, in nonfree_upstream/<entry id>/<part> (part_path) with its own pinned record at
    // the entry's commit, its licence and terms; its skills read from there (PackSkill.part). The
    // entry's area is its own licence's (harness.entries.areas.area); each part shows its own licence
    // on the entry's card and page and is asked about before a plan uses it, as a non-free entry is
    // (harness.entries.areas.part, harness.haskap_agents.planner.licence_question).
    NonFreePart {
        licence: Str => checks::not_free;
        // Its licence files, in its source folder (as upstream.licence_files are in the entry's).
        licence_files: List<Str>;
        authors: Str = "";
    }

    // A remote MCP server a pack gives its host (Knowledge Work's connectors: Snowflake,
    // BigQuery, Atlassian...), on the person's own account with the service (``account``,
    // harness.entries.accounts), connected in the entry's Setup. Its address is ``url``, or the
    // account's ``url_env`` field when each person's server has an address of their own (a
    // Snowflake account's, a Databricks workspace's). The host sends the account's ``token_env``
    // field in the ``header`` it names (``scheme`` before it: "Bearer"), read by the host from its
    // own environment, so the token is never written into a file or a command line. The server's
    // host is reached through the run's one way out, on port 443 only, each connection recorded.
    // It is given only when its account is connected; all of its tools are offered.
    PackRemoteMcp {
        account: Str;
        url: Str = "";
        url_env: Str = "";
        token_env: Str;
        header: Str = "Authorization";
        scheme: Str = "Bearer";
        // The server works without the account too (its free access, BGPT's): given on every run,
        // its header added only when the person connected the account.
        token_optional: bool = false;
        // HTTP Basic authentication (DataForSEO's): the account's login field; ``token_env`` is
        // then its password field, and the host is given "Basic <base64(login:password)>", made by
        // Haskap for the run under basic_auth_env(token_env) (harness.entries.accounts.env_for).
        basic_user_env: Str = "";
    }

    // What of a pack's MCP server needs one of its accounts (PackMcp.by_account).
    PackMcpAccount {
        tools: List<Str> = ();
        unset: List<Str> = ();
    }

    // An MCP server a pack gives its host (MCP for Blender's), served over stdio by a program of
    // the pack's installation inside the host's jail. In ``args`` and ``env``, "{install}",
    // "{source}" and "{adapter}" are the pack's installation, pinned source and adapter folder;
    // "{adapter_url}" that folder as a file: URL (what Node's --import takes on every platform: on
    // Windows it reads "C:\..." as a URL of scheme "c:"). In ``env``, "{theme}" is the colours of the
    // theme the person uses in Haskap as JSON (harness.record.theme), "{}" when none was told: for a
    // server whose pictures are drawn in it.
    PackMcp {
        // The program, a path in the pack's installation ("venv/bin/python").
        command: Str;
        // Its program on a platform where it is elsewhere in the installation, by platform
        //   ({windows-x64: node/node.exe}: nodejs.org's Windows zips keep node.exe at the top).
        platform_commands: Map<Str> = {};
        args: List<Str> = ();
        env: Map<Str> = {};
        // The only tools of it the host may call (each allowed by name; the rest are refused).
        tools: List<Str>;
        // Its tools that run code, by the argument holding the code: Haskap's command check sees
        //   each call before it runs, as it sees a shell command (the host's pre-tool hook).
        code_tools: Map<Str> = {};
        // The language of that code, which the check is shown it as: Python (`python3 -c ...`,
        //   MCP for Blender's scripts), GDScript (a script Godot runs, Godot AI's) or JavaScript
        //   (`node -e ...`, Playwright's).
        code_language: OneOf<PackLanguage> = "python";
        // The argument of a JavaScript ``code_tools`` tool that names a file whose code it runs instead
        //   (Playwright's "filename"): the check is shown that file (`node -- <file>`).
        code_files: Map<Str> = {};
        // Its tools the host may call only with these ops (the call's "op" argument, as a
        //   `<domain>_manage` tool takes it): {tool: its ops}. Any other op is refused by the
        //   host's pre-tool check before it runs (a read-only status alone, say).
        ops: Map<List<Str>> = {};
        // What of it needs one of the pack's accounts (promptfoo Cloud's sharing and remote
        //   generation): {account: its tools the host may call too, and the variables of ``env``
        //   left out}, both only when the person connected that account
        //   (harness.entries.packs.mcp_servers). The account's own variables reach the server
        //   from its host's environment, as every account of the pack's do.
        by_account: Map<Arc<PackMcpAccount>> = {};
        // The pack's account the whole server works on (Ahrefs' and Firecrawl's own): it is given to
        //   the host only when the person connected that account, as an extension's installer adds
        //   its server only with a key. "": it is always given.
        account: Str = "";
        // Whether a tool of it waits for the person's answer to what Haskap asks them for it (its
        //   adapter's sender on this computer: harness.entries.senders, browser-use's
        //   browser_feedback): the server is given the run's ask socket (HASKAP_ASK_SOCKET) and its
        //   host lets one call take as long as a question waits (packs.mcp_servers).
        asks: bool = false;
    }

    // A program of a skill pack that runs on one of its pinned images (sandbox.engine_images),
    // not in its host's jail: its host calls it by its command name, and Haskap's container
    // engine runs it in a container of that image that sees only its host's own writable places
    // (with its host's covers), these read-only folders of the pack's installation, and no
    // network; the command is checked first and held to the pack's memory limit
    // (adapters/_shared/injail/container_tool.py, harness.entries.broker).
    PackContainerTool {
        // The image it runs on: the ref of one of the pack's sandbox.engine_images.
        image: Str;
        // The program and its first arguments, as the image has them (its own entrypoint, when
        //   the image's program needs one: MLT's dumb-init and xvfb-run before melt).
        argv: List<Str>;
        // Folders of the pack's installation bound read-only in its containers, by the path
        //   inside the container (a TeX tree of the packages the image lacks).
        mounts: Map<Str> = {};
        // Its own documented settings in its container, never a path where programs or
        //   libraries are found, a way out, a key or a token.
        env: Map<Str> = {};
    }

    // A writable copy of a folder of a pack's installation that its host's tools run from, kept
    // across its runs in Haskap's data (harness.entries.packs.prepare_checkout): for a tool
    // collection whose launchers find their environments and write their caches inside their own
    // checkout (godogen_assets' bin/*, each running <part>/.venv/bin/python, qwen-image's
    // quantized model in image/models/). Copied again from the installation only when the pinned
    // source changes (what a tool or the host wrote there stays), bound read-write in its host's
    // jail at its own path on this computer only, and named to the host by ``env``.
    PackCheckout {
        // Its folder's name.
        name: Str;
        // The installation's folder it is a copy of (a download's ``to``); with ``optional``, that
        //   optional data set's folder.
        source: Str;
        // The optional data set (install.optional_data) holding ``source``, when it is not the
        //   installation's own: a collection the person accepts before it is fetched (godogen_assets,
        //   which has no licence). The checkout is made only once that set is here, and the pack's
        //   other sets laid out in it (``hub``, ``data``) are fetched only then; "" for the
        //   installation's.
        optional: Str = "";
        // The variable naming its path to the host ("GODOGEN_ASSETS").
        env: Str;
        // More variables naming the same path, for its other tools' own settings (gstack's state
        //   kept by gstack as GSTACK_STATE_ROOT and gbrain's as GBRAIN_HOME).
        env_also: List<Str> = ();
        // Folders in the copy where folders of the installation are bound read-only, each when the
        //   installation has it (an environment installed only on a computer with an NVIDIA GPU:
        //   "image/.venv": "envs/assets-image"), by the path in the copy; an empty folder otherwise.
        links: Map<Str> = {};
        // Folders of the copy first on its host's PATH (its launchers: "bin").
        path: List<Str> = ();
        // A folder in the copy made the Hugging Face Hub's cache (HF_HUB_CACHE, offline) of the
        //   pack's optional data sets that are Hub snapshots (optional_data hub) and are here.
        hub: Str = "";
        // Optional data sets laid out in the copy as its setup downloads them into a folder
        //   (`hf download --local-dir`, a release unpacked into deps/), by the folder in the copy:
        //   each file of the set (its ``to``) a link at <folder>/<to> to the set's own (bound
        //   read-only at its own path), made anew each time, over the copy's own file there; none
        //   for a set that is not here ({"rig/Make-It-Animatable": "make-it-animatable"}).
        data: Map<Str> = {};
    }

    // What a skill pack is: the host agents it runs on (in order of preference) and what it
    // gives them: skills, and for a pack whose instructions run an engine, that engine's pinned
    // programs (``tools``), its MCP servers (``mcp``) and a brief.
    // A writable copy of a pack's pinned source its host works in (a project that writes its own
    // state and output into its own tree): made by Haskap in the run's scratch before the host
    // starts (harness.entries.packs.prepare_workdir), never written back to catalog_upstream/.
    PackWorkdir {
        // The copy's folder name in the run's scratch.
        name: Str;
        // Folders in the copy where folders of the pack's installation are bound read-only in its
        //   host's jail (its installed packages, such as a render engine's node_modules,
        //   harness.entries.broker), by the path in the installation.
        links: Map<Str> = {};
        // Files of the adapter folder put over the copy's own (its configuration: limits Haskap
        //   sets, such as paid tools capped at nothing), by the path in the copy.
        files: Map<Str> = {};
    }

    // What a pack that is a Claude Code plugin offers besides its skills: its own plugin agents
    // and hooks, folders of its pinned source put in the plugin folder Haskap gives Claude Code
    // (adapters/claude_code_adapter/runner.py), read-only, under the names Claude Code reads them
    // by (agents/, hooks/hooks.json), with the folders its hooks run programs from beside them
    // (${CLAUDE_PLUGIN_ROOT}/<name>). Its hooks run on Codex and OpenCode too, each event put in Claude
    // Code's words (adapters/_shared/skills.plugin_hooks, injail/plugin_hooks.py). Its agents are
    // Claude Code's alone unless ``everywhere``: elsewhere their roles run as the host's own
    // sub-agents from the skills' prompts. Each agent may only narrow what Claude Code allows (its tools); each hook is a
    // command of the pinned source, run beside Haskap's own hooks, never instead of them
    // (harness.entries.packs.problems checks both).
    // With ``everywhere`` its agents are part of how the pack works, so every host is given them:
    // Codex as agent roles and OpenCode as sub-agents, as a pack of several plugins' agents are
    // (harness.entries.packs.role_sets). Such an agent may name any model (every one runs on the
    // run's) and have the front matter a project's own agents have (packs.PROJECT_AGENT_KEYS).
    PackPlugin {
        // Its agents folder in the source: Markdown files, one agent each.
        agents: Str = "";
        // More agents of its own kept elsewhere in the source, one Markdown file each, given with
        //   those of its agents folder under their files' names (an extension's own agent, which its
        //   installer copies beside them: claude-seo's extensions/matomo/agents/seo-matomo.md).
        //   Alone, for a source whose agents are files among others of a folder (Playwright's).
        more_agents: List<Str> = ();
        // What each word its agents' ``tools`` are named by, that is not a tool of Claude Code's, is
        //   there, for agents written once for every coding agent (Playwright's "search" and "edit",
        //   which its own installer puts in each one's words): with it, a tool named
        //   "<MCP server>/<tool>" is that tool of the pack's own server (pack.mcp). Each host is given
        //   the agents with their tools so named (harness.entries.packs.agent_tools).
        agent_tools: Map<List<Str>> = {};
        // Its slash commands folder in the source: Markdown files, one command each.
        commands: Str = "";
        // Its hooks folder in the source, holding hooks.json.
        hooks: Str = "";
        // A project settings file of the source (.claude/settings.json) whose "hooks" are its hooks
        //   instead of a hooks.json: each "$CLAUDE_PROJECT_DIR/<the hooks folder>/" it names (or, in
        //   an example the person fills in, "/ABSOLUTE/PATH/<a folder>/<the hooks folder>/") is the
        //   plugin's hooks folder (${CLAUDE_PLUGIN_ROOT}/hooks/), so they run its shipped scripts as
        //   a plugin's do, each checked first. "": its hooks folder's hooks.json.
        hooks_settings: Str = "";
        // More of its hooks folder's scripts to run, by event ({"SessionStart": [handoff-read.sh]}),
        //   which its documents name for events its settings file leaves to the person.
        more_hooks: Map<List<Str>> = {};
        // Other folders of the source its hooks run programs from, each found by its folder name
        //   at the plugin's root.
        folders: List<Str> = ();
        // Whether its agents and commands are given on every host it runs on, not on Claude Code
        //   alone (its hooks are given on every host either way).
        everywhere: bool = false;
    }

    // A program the person installed themselves that its runs use and Haskap cannot ship (Unity's
    // editors, an Unreal Engine installation): the folder the person names in the entry's Setup, the
    // plain field ``field`` of its account ``account`` (one of its manifest's ``accounts``, never a
    // secret one), given to its host's jail read-only at that same path, after it is checked to be a
    // real folder (no link on its path), none of Haskap's own or of the folders of secrets, holding a
    // file one of ``marks`` matches (globs under the folder: "*/Editor/Unity" for Unity Hub's
    // editors folder); its ``bin`` folders (relative) first on PATH and the folder under ``field``'s
    // variable (harness.entries.own_programs, harness.entries.broker). Not saved: left out, and its
    // skills say what works without it.
    PackOwnProgram {
        // The program as the person reads it ("Unity editors").
        name: Str;
        account: Str;
        field: Str;
        marks: List<Str>;
        bin: List<Str> = ();
        // Folders in it where the program itself writes as it runs (a source-built Unreal Engine's
        //   Engine/Saved, Engine/Intermediate and Engine/DerivedDataCache), bound read-write over
        //   the read-only folder where they are there, each checked as the folder is.
        writes: List<Str> = ();
    }

    // A pack's own account with its vendor (Impeccable's), kept in a folder of Haskap's for this
    // entry (harness.entries.vendor_signins) that is bound read-write into its host's jail on every run,
    // its tools pointed at it by their own settings (``env``, "{account}" being the folder). The
    // person signs in with the Sign in button on its page or plan card, which runs the vendor's own
    // sign-in command (``signin``) in a sandbox of its own, its window opened on the person's
    // screen or its questions in a guided terminal on the page (harness.entries.vendor_signin_session);
    // Haskap never reads the credential: it reads only the vendor's own signed-in marker
    // (``state_file``, a JSON file that holds no secret, whose ``state_key`` is true when signed in).
    PackAccount {
        // The account as the person reads it ("Impeccable account").
        name: Str;
        // Whether the pack cannot do its work without it (a vendor's editor that needs its licence,
        //   or a tool that signs in as the person's own account): a plan or run that uses it waits
        //   until the person signed in. False: optional, ``adds`` says what signing in adds.
        required: bool = false;
        // What signing in adds, for an optional account ("signing in keeps your critiques and
        //   audits"); "" for a required one.
        adds: Str = "";
        // The vendor (as the page says "Sign in to <vendor>"): "Impeccable".
        vendor: Str = "";
        // How its sign-in shows: "window" (the vendor’s own window, opened on the person’s screen)
        //   or "terminal" (its questions in a guided terminal on the page: Impeccable).
        signin_how: OneOf<SigninHow> = "terminal";
        env: Map<Str> = {};
        // Folders under a home where the vendor's own tools keep their sign-in, activation or
        //   licence, for tools that have no setting to keep it elsewhere: each is kept in the
        //   account folder    #   as home/<the same path> and bound read-write at that path in its host's jail home.
        //   The person's own sign-in command, run in their terminal, is given that folder as its
        //   home ("HOME={account}/home ..."), so it writes there.
        home: List<Str> = ();
        // Those folders on a platform where the vendor's tools keep them elsewhere under a home, in
        //   place of ``home`` there ({windows-x64: [AppData/Roaming/UnityHub]}); its programs are
        //   told that AppData is the home's own (harness.entries.vendor_signins.home_env).
        platform_home: Map<List<Str>> = {};
        // Those of its folders the vendor's programs are kept in and run from, as they update themselves
        //   there ({Steam: [config]}), each with the folders in it that are the account itself. A run
        //   may write them, so the sign-in is given only the account's own folders of them, and
        //   keeps programs of its own (harness.entries.vendor_signins.shared).
        programs: Map<List<Str>> = {};
        // The sign-in and sign-out commands, as words for the person's terminal: "{account}" is
        //   the folder, "{install}" the pack's installation.
        signin: Str;
        signout: Str = "";
        // A glob in the folder for the vendor's signed-in marker, and its key; with no key, the
        //   marker's being there is the sign-in (a vendor whose marker is not JSON, such as a
        //   licence file; Haskap never reads it).
        state_file: Str;
        state_key: Str = "signed_in";
        // Further globs in the folder whose file's being there is a sign-in too, never read: a
        //   licence activated without the vendor's sign-in (Unity's serial: its Unity_lic.ulf).
        state_also: List<Str> = ();
    }

    Pack {
        hosts: List<Str>;
        skills: List<Arc<PackSkill>> = ();
        // The listed entry whose pinned source ``skills``' folders are in, when not this pack's own
        //   ("" for its own): a non-free entry that gives a free pack's skills for its vendor's
        //   program (SteamCMD for Game Dev Skills' steam-publish skill), those skills read from
        //   that pack's source, unmodified at its pin and under its licence.
        skills_from: Str = "";
        // Listed skill packs whose tools and settings its runs are given too, when the person has
        //   installed them (and accepted their licence, if they ask for one): a non-free companion
        //   that a free pack's skills use where it is there, never one it needs (Game Dev Skills'
        //   Godot exports Android builds with the Android SDK). Its tools come after the pack's own
        //   (a name the pack has is the pack's), its settings never over the pack's
        //   (harness.entries.broker, _companions).
        companions: List<Str> = ();
        // What each companion is used for, in the person's words ({"android-sdk": "Android
        //   export"}), said on its card's "Works best with" line beside a link to its card.
        companion_uses: Map<Str> = {};
        // The vendor programs its runs cannot do without (adapters/index.yaml requirements, each
        //   with a manifest, pins, licence and installation of its own and no card), with what each
        //   asks of the person, in words its card says after "Needs" ({"android-sdk": "Google's
        //   Android SDK and your acceptance of its licence"}). Installed with it, its licence accepted
        //   first; its tools and settings given to every run as a companion's are
        //   (harness.entries.broker, _companions).
        requires: Map<Str> = {};
        // Programs of the pack's own installation (install.method release: the engine its
        //   instructions run, such as Godot), by the command name its instructions call them by
        //   ({"godot": "<path in the installation>"}): each is bound read-only into its host's
        //   jail and found first on its PATH (harness.entries.broker).
        tools: Map<Str> = {};
        // Programs of its installation on some platforms only (PLATFORMS), by platform then
        //   command name: given as ``tools`` are where this computer is that platform (a program
        //   its project publishes for Linux alone, such as LibreOffice's Linux build, beside tools
        //   it has everywhere).
        platform_tools: Map<Map<Str>> = {};
        // Haskap's own shims in its adapter folder that its host runs as commands, by command name
        //   ({"browser-use": "shim/browser-use"}: a pack's CLI on its pinned environment, at its
        //   relay browser): each a link first on its host's PATH beside ``tools``
        //   (harness.entries.packs.tools), the shim's folder read-only in its host's jail.
        adapter_tools: Map<Str> = {};
        // Haskap's own shims in its adapter folder on some platforms only (PLATFORMS), by platform
        //   then command name: a program its source's own scripts call that such a computer lacks
        //   (rsync on Windows: {"windows-x64": {"rsync": "shim/rsync.py"}}), given as ``tools`` are.
        platform_adapter_tools: Map<Map<Str>> = {};
        // The sign-ins of sites the person chooses from a browser on this computer, which the pack's
        //   own cookie import reads from that browser's folder and keyring (gstack's
        //   setup-browser-cookies): its adapter folder's browser_signins.py lists the browsers'
        //   profiles and sites for its Setup, keeps the choice and, before each run on this computer,
        //   makes the jail's copy of the chosen sites' cookies alone under a key of the run's own
        //   (harness.entries.broker, harness.ui.entries_routes).
        browser_signins: bool = false;
        // A file in the pack's adapter folder whose text its host is given before the task: how
        //   the pack is used in Haskap's sandbox and where its outputs go. In it, "{outputs}" is
        //   the run's outputs folder and "{install}" the pack's installation
        //   (harness.entries.packs.brief).
        brief: Str = "";
        // MCP servers it gives its host, by the name the host calls them by (harness.entries.packs
        //   .mcp_servers; adapters/claude_code_adapter/runner.py).
        mcp: Map<Arc<PackMcp>> = {};
        // Remote MCP servers it gives its host on the person's own accounts (PackRemoteMcp), by the
        //   name the host calls them by (harness.entries.packs.remote_mcp_servers).
        remote_mcp: Map<Arc<PackRemoteMcp>> = {};
        // Settings its tools read from the environment (their own documented switches, such as
        //   telemetry off), set in its host's jail beside the host's own (harness.entries.broker):
        //   never one of Haskap's or a control's (_PACK_ENV_REFUSED), never over one the host set.
        //   "{install}" in a value is the pack's read-only installation. A pack whose git pushes with
        //   the person's account has its commits made by them: PACK_PERSON's lines.
        env: Map<Str> = {};
        // More such settings on one platform alone, by platform (PLATFORMS), over env's there
        //   (CodeQL's Python extractor told on Windows to start `python`, as it has no `py` there).
        platform_env: Map<Map<Str>> = {};
        // Its own Python environment in its installation (install.method pip-venv: "venv"), for a
        //   pack whose scripts its host runs with `python3`: that environment's bin folder is put
        //   first on its host's PATH (after its tools), so `python3` is the environment's own, with
        //   its pinned packages (harness.entries.broker). A link to its python would not do: Python
        //   finds its environment beside the program it was started as.
        python: Str = "";
        // Whether its pinned source is on that environment's path too (PYTHONPATH), for a project run
        //   from its source (install.source_use: path) whose skills have the host write programs
        //   that import it (ShinkaEvolve's evaluate.py).
        python_source: bool = false;
        // Folders of its installation its skills name by a fixed path under the home, by that path
        //   (gstack's skills run ~/.claude/skills/gstack/bin/...: {".claude/skills/gstack": "gstack"}):
        //   each a link at that place in its host's jail home to the folder, which is read-only with
        //   the rest of the installation (harness.entries.broker). Only a link: the host reads no
        //   settings or skills from it (a pack's skills are its run's only ones), and it can change
        //   nothing through it.
        home_links: Map<Str> = {};
        // Folders under its host's home where its scripts keep what a later run reads (claude-seo's
        //   drift baselines, ".cache/claude-seo"): each held in the home Haskap keeps for the pack
        //   (sandbox.home: harness.entries.homes) and bound read-write at that place in its host's
        //   jail home, on this computer (harness.entries.broker). A machine's run starts without
        //   them. () (the default): what its scripts write under the home ends with the run.
        keeps: List<Str> = ();
        // A writable copy of its pinned source its host works in (PackWorkdir); its brief names it
        //   "{workdir}".
        workdir: Option<Arc<PackWorkdir>> = None;
        // A writable copy of a folder of its installation kept across its runs (PackCheckout: a
        //   tool collection whose launchers expect their own writable checkout).
        checkout: Option<Arc<PackCheckout>> = None;
        // Folders of its installation holding libraries its tools' builds link against (the ALSA
        //   and libudev files Bevy links against on Linux, from pinned packages), each with its
        //   pkg-config files in a pkgconfig/ folder inside: named to its host's builds by the
        //   broker, after the host's own, as PKG_CONFIG_PATH (their pkgconfig folders) and
        //   LIBRARY_PATH (the folders, where the C linker finds a library it is told to link).
        //   Only build-time search paths into the read-only installation; never where programs are
        //   loaded from (LD_LIBRARY_PATH stays refused). A pack pinned for several computers names
        //   each one's folder (x86_64-linux-gnu, aarch64-linux-gnu): only those this installation
        //   has are named.
        libraries: List<Str> = ();
        // Whether every program started in its host's jail is also checked at the kernel before
        // it runs (harness.runtime.execve_guard: refused unless Haskap's command check allows
        // it), beside the host's own hooks: for a pack whose tools run commands the host's hooks
        // never see (the commands a VHS tape types into its own shell). The host's controls stay
        // as they are; this only adds the exec check over the whole jail.
        exec_check: bool = false;
        // Its programs that run on its pinned images rather than in its host's jail, by the
        //   command name its host calls them by (PackContainerTool): each a link first on its
        //   host's PATH to Haskap's container tool (harness.entries.broker).
        container_tools: Map<Arc<PackContainerTool>> = {};
        // Its Claude Code plugin's own agents and hooks (PackPlugin), for a pack that is one and
        //   runs on Claude Code; None for every other pack.
        plugin: Option<Arc<PackPlugin>> = None;
        // A folder of its source holding its own sub-agents as its author wrote them for Codex, one
        //   TOML file each (harness.entries.packs.codex_agents), given on every host as that host's
        //   own sub-agents: on Codex as written, on Claude Code and OpenCode under the same name with
        //   "-" for "_" and the same instructions (impeccable's skill calls them so on each).
        codex_agents: Str = "";
        // For a pack that is a marketplace of several Claude Code plugins (Trail of Bits'), or one
        //   plugin given whole ("." for the source itself): the
        //   folders of its source each holding one plugin (.claude-plugin/plugin.json naming it),
        //   each offered whole as a plugin of its own under its own name, as its marketplace
        //   installs it (harness.entries.packs.pack_plugins): its skills, sub-agents, slash
        //   commands, hooks (each command a hook runs checked by Haskap first) and Workflow
        //   scripts, read-only. On Codex its sub-agents are agent roles and on OpenCode its
        //   sub-agents are agents and its commands commands (harness.entries.packs); its command
        //   hooks run on both (adapters/_shared/skills.plugin_hooks).
        plugins: List<Str> = ();
        // For a plugin of ``plugins`` whose hooks are for a project set up for them (Cloud and DevOps
        //   Skills' protect-mcp: a policy or a key in the project), by the plugin's name: the files of
        //   the working copy one of which must be there for its hooks to do anything, looked for each
        //   time. Its marketplace has a person install such a plugin by itself; here the pack's
        //   plugins come together.
        hooks_when: Map<List<Str>> = {};
        // Whether its own programs write Workflow scripts as it works, which its host starts with
        //   Claude Code's Workflow tool (Academic Research Skills' screening), where its plugins
        //   hold none themselves. Read on Claude Code only; no other host has that tool.
        workflow_tool: bool = false;
        // Its own account with its vendor, kept for the person by Haskap (PackAccount); None for
        //   a pack with none.
        account: Option<Arc<PackAccount>> = None;
        // Programs of the person's own its runs use where the person named their folder
        //   (PackOwnProgram).
        own_programs: List<Arc<PackOwnProgram>> = ();
        // Its tools' own model calls, through the proxy on its host's run's grant (this module's
        //   header: an own-client entry's ``models.tool_routes`` and ``models.intercept``).
        tool_routes: List<Arc<ToolRoute>> = ();
        intercept: List<Str> = ();
        // Where its tools read their own keys from a .env file, as a path under its host's home
        //   (".ppt-master/.env"): written for each run with the saved fields of the accounts its
        //   manifest declares (``accounts``, harness.entries.accounts) that the person connected,
        //   mode 0600 in the run's private scratch, and removed when the run ends; never in an
        //   environment, never logged. "" for a pack whose tools take none.
        accounts_env: Str = "" => checks::accounts_env;
        // Its accounts whose keys never enter its host's jail, whose commands could read them: an own
        //   client's that only its own runs use (ShinkaEvolve's Weights & Biases, which none of its
        //   skills uses), and one only its sender on this computer uses, once the person has said yes
        //   (Frontend Slides' Vercel: harness.entries.senders).
        accounts_apart: List<Str> = ();
        // "read" or "full": the keys of the accounts its host is given stay outside its jail, where a
        //   placeholder works at that account's own server alone, as harness.entries.contract
        //   .LaunchPlan.keys_outside does for a launch of its own (DuckDB's database servers).
        keys_outside: OneOf<KeysOutside> = "";
        // False: the accounts its manifest declares are for its own entry points alone (OSV-Scanner's
        //   scan signs in to the person's registries; its pack's host agent is given none of them,
        //   nor their servers).
        host_accounts: bool = true;
        // Host agents whose pinned client its scripts start as a command inside its host's jail
        // (skill-creator's `claude -p`): "claude-code" gives `claude`, the pinned Claude Code
        // under Haskap's controls (adapters/_shared/injail/nested_claude.py), its model requests
        // on the pack's "anthropic" tool route (a grant of the run; on the Claude plan, answered
        // by the plan's own client when the route is ``plan``). "codex" gives `codex`, the pinned
        // Codex under Haskap's controls (adapters/_shared/injail/nested_codex.py: `codex exec`,
        // `codex app-server` on stdio and `codex login status`), its model requests on the pack's
        // "openai" tool route (on the ChatGPT plan, answered by the plan's own client when the route
        // is ``plan``).
        // "gemini-cli" gives `gemini`, the gemini-cli entry's pinned Gemini CLI under Haskap's controls
        // (adapters/_shared/injail/nested_gemini.py: a headless prompt), its model requests on the
        // pack's "gemini" tool route (the person's Gemini API key), when that entry is installed.
        // "antigravity" gives `agy` (adapters/_shared/injail/nested_agy.py: a headless prompt that may
        // read the project), its requests on the pack's "antigravity" tool route, each answered by the
        // person's own signed-in Antigravity CLI outside the jail.
        clients: List<OneOf<Clients>> = ();
        // An entry of its own (kind own-client) whose project also gives a coding agent its tools (its
        // MCP server, its skill): the controls its entry points that run on its hosts (those that
        // ``uses`` a host's) deliver, exactly as its hosts deliver them (harness.entries.packs
        // .problems), beside the entry's own ``controls`` for the runs of its own program. {} for a
        // skill pack, whose controls are its hosts' already.
        controls: Map<Str> = {} => checks::pack_controls;
    } + {
        // Returns: Its tools' settings on ``platform`` (a PLATFORMS name): env, with that platform's
        //   platform_env over it.
        fn env_on<'py>(slf: &Bound<'py, Self>, platform: &str) -> PyResult<Bound<'py, PyDict>> {
            let (py, it) = (slf.py(), data::<super::Pack>(slf)?);
            let out = PyDict::new(py);
            let more = it.platform_env.get(platform);
            for (k, v) in it.env.iter().chain(more.iter().flat_map(|e| e.iter())) {
                out.set_item(k, v.give(py)?)?;
            }
            Ok(out)
        }

        // The highest risk tier of the skills it offers; a pack whose host runs its tools is R1 at least (each
        // command checked first), as is one whose plugin hooks run its programs.
        #[getter]
        fn tier(slf: &Bound<'_, Self>) -> PyResult<&'static str> {
            Ok(data::<super::Pack>(slf)?.tier())
        }
    }

    // Model requests one run of an entry point made in Haskap's own tests and live checks, for
    // a cost estimate before a person has runs of their own (harness.host.estimate, labelled
    // "from Haskap's tests"): on which "route/model", how few and how many requests (Haskap's
    // own safety checks of its commands included), over how many runs, and when and how it was
    // measured; and, when it was timed, how few and how many minutes a run took (``minutes``: the
    // graph's "usually about N min" before a person has runs of their own, harness.host.step_time).
    Usage {
        entry_point: Str;
        model: Str;
        requests: Range<i64>;
        runs: i64 = 1, ge 1;
        measured: Str;
        minutes: Option<Range<f64>> = None;
    }

    // When another entry is the better choice (Choose.instead): ``entry``, its id, and ``when``, the
    // rest of "choose it when ...".
    Instead {
        entry: Str => checks::instead_entry;
        when: Str, min_length 10, max_length 200;
    }

    // What Haskap chooses the entry by, against the others that serve the same need
    // (harness.entries.overlaps.NEEDS, named under ``for``): what it is best at, when to choose another
    // one, and what about it takes time that its other fields do not say (where it runs, its memory,
    // its containers and its size are read from those: harness.haskap_agents.entry_choice). Read by a
    // model only, so it is in English. Each fact is taken from ``sources``: files of its pinned
    // source, or manifest.yaml for what this adapter does. One with no source is left out.
    Choose {
        needs as "for": List<Str>, min_length 1;
        best_at: Str, min_length 30, max_length 280;
        instead: List<Arc<Instead>>, min_length 1, max_length 4;
        takes: List<Str> = (), max_length 3;
        sources: List<Str>, min_length 1;
    }

    // One pinned revision a model cache keeps: a Hugging Face repository (a model's or a dataset's)
    // at an immutable commit. Only files of these revisions stay in the cache between runs.
    CacheRevision {
        repo: Str => checks::cache_repo;
        revision: Str => checks::cache_revision;
        kind: OneOf<RevisionKind> = "model";
    }

    // A model cache the entry keeps between its runs (harness.entries.entry_cache): files its run
    // downloads itself that Haskap cannot pin by sha256 beforehand (gated weights whose hash only an
    // approved account sees), kept in a folder of the entry's own under Haskap's data root, bound
    // read-write into its jail at one fixed place (the only writable place it adds), checked
    // against the sha256 Haskap recorded after the first download before every later run, and
    // removed with its installation. ``holds`` is what it is (CACHE_HOLDS), ``what`` says in words
    // what it keeps ("DeepSpot-M's weights"), ``revisions`` the pinned revisions it may keep:
    // anything else written there is removed after each run.
    Cache {
        holds: OneOf<Holds>;
        what: Str;
        revisions: List<Arc<CacheRevision>>;
        // Whether it also keeps between runs what its run's Hub client downloads that is none of
        //   ``revisions`` (another skill's models and datasets), as a person's own Hugging Face cache
        //   keeps it between sessions: in a folder of its own beside the checked files, only as the
        //   Hub lays it out, never checked against a record (harness.entries.entry_cache HUB). False:
        //   only the pinned revisions are kept, everything else removed after each run.
        keep_other_downloads: bool = false;
    }

    EntryManifest {
        schema_ as "schema": i64 => checks::schema;
        id: Str => checks::entry_id;
        name: Str;
        summary: Str;
        outcome: Str;
        // "skill-pack": a set of Agent Skills run on a host agent entry (``pack``), which makes
        //   its model requests: it has no install of its own (``install.method: none``; a pack
        //   that gives its host an engine's programs installs them as a release) and no
        //   ``models`` (its host's), and its entry points ``uses`` one of its host's, but any that
        //   starts its project's own program for the person, with no model (EntryPoint.controls).
        // "own-client" with a ``pack`` too: a program of its own whose project also gives a coding
        //   agent its tools (its MCP server, its skill: OSV-Scanner's experimental-mcp, browser-use's
        //   skill). One entry, as one project: its entry points with ``argv`` run its own program on
        //   its own ``models`` and ``controls``; those that ``uses`` a host's run on its pack's hosts
        //   as a skill pack's do, delivering ``pack.controls`` (on_host).
        kind: OneOf<EntryKind>;
        // The catalog shelf it sits on, and its group on a shelf that has groups
        // (harness.entries.shelves), chosen by hand. Required of every listed entry
        // (harness.entries.registry); None only for an adapter that is not listed.
        shelf: Option<Str> = None;
        group: Option<Str> = None;
        // What tells it apart from the entries that serve the same need (Choose); None for one with
        // nothing like it in the catalog (tests/entries/test_choose_facts.py names those).
        choose: Option<Arc<Choose>> = None;
        upstream: Arc<Upstream>;
        // The unmodified upstream copy, catalog_upstream/<id> (nonfree_upstream/<id> for a licence
        // that is not free: harness.entries.areas); None only for a proprietary program that may
        // not be copied (Claude Code), which is pinned by its binary's hash instead
        // (``install.method: binary``, its version in ``upstream.tag``).
        source: Option<Arc<Source>> = None;
        install: Arc<Install>;
        entry_points: List<Arc<EntryPoint>>;
        // None only for a skill pack, whose host's routes are used.
        models: Option<Arc<Models>> = None;
        // A skill pack's hosts and skills (kind skill-pack), or an own client's agent mode (kind
        //   own-client: what its entry points that run on a host give it).
        pack: Option<Arc<Pack>> = None;
        // The parts of its project under a licence that is not free, by name (NonFreePart): each
        //   kept in nonfree_upstream/<id>/<name> (part_path); {} for an entry with none.
        nonfree_parts: Map<Arc<NonFreePart>> = {};
        // The host-agent entries (PACK_HOSTS) an orchestrator starts as its own sub-agents, each
        // that entry's pinned binary configured as its own adapter configures it
        // (adapters/_shared/host_agents.py): their installations are bound read-only into its
        // jail (harness.entries.broker), and a plan's own client among them lets it use that
        // plan natively (harness.entries.support). () for every other entry.
        agents: List<Str> = () => checks::agents;
        // The third-party accounts of its own it can use (harness.entries.accounts.ACCOUNTS ids: a
        // messaging bot, an image service's key), connected in Settings and handed to its run only
        // at run time; () for none.
        accounts: List<Str> = () => checks::accounts;
        // How it uses each of them: needed (for which feature) or optional (what it adds)
        // (AccountUse); an account not named here is optional. Keys are among ``accounts``.
        account_use: Map<Arc<AccountUse>> = {};
        // Programs of the person's own it uses where they are installed (OptionalTools), or None.
        optional_tools: Option<Arc<OptionalTools>> = None;
        // Things a person should know before using it, in plain words, shown in its View workflow
        // (e.g. a part an outside service's terms keep Haskap from running); () for none.
        notices: List<Str> = ();
        network: Arc<Network> = [Network];
        sandbox: Arc<Sandbox> = [Sandbox];
        // The model cache it keeps between its runs (Cache), or None for none.
        cache: Option<Arc<Cache>> = None;
        compute: Arc<Compute> = [Compute];
        controls: Map<Str> => checks::controls;
        risk: Arc<Risk> = [Risk];
        tests: Arc<Tests> = [Tests];
        // What Haskap's own tests measured of its runs (for estimates; () when none).
        usage: List<Arc<Usage>> = ();
        // The cells of its support matrix it does not support on purpose, each with its reason
        // (SupportException); () for an entry that works on every connection and compute.
        exceptions: List<Arc<SupportException>> = ();
        // Its own steps, drawn by hand at a high level (harness.entries.entry_graph; Haskap's ring
        // around them is never written here). None: its graph is not drawn yet.
        graph: Option<Arc<Graph>> = None;
        // Where Haskap or the person can step in beside the points every entry has (between its
        // own steps, and inside the project: its hooks), and the connections on which a note
        // cannot reach it while it runs, each with its reason (harness.entries.injection). None:
        // only the points every entry has.
        injection: Option<Arc<Injection>> = None;
        // How its project's signals map to the steps of its graph (harness.entries.signals): its
        // model requests, tool calls, commands, files and log lines. None: the default mapping.
        signals: Option<Arc<Signals>> = None;
        // The run modifiers its adapter does not honour on purpose, each with its reason
        // (harness.host.modifiers; held by tests/entries/test_modifiers.py as connections are).
        modifiers: Option<Arc<ModifierSupport>> = None;
        // The model requests recommended for one run of it, or None (Limits).
        limits: Option<Arc<Limits>> = None;
    } + {
        // Returns: The platforms it runs on: compute.platforms, else a release's builds, else its
        //   install.extra's, else every platform but Windows (DEFAULT_PLATFORMS).
        #[getter]
        fn platforms<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
            PyTuple::new(slf.py(), data::<super::EntryManifest>(slf)?.platforms())
        }

        // Returns: The pin this entry's parts for ``platform`` (a Mac's or Windows') were made for, in short_pin's
        //   form (upstream.other_systems), or "" where nothing says, as for Linux.
        fn made_for(slf: &Bound<'_, Self>, platform: &str) -> PyResult<String> {
            Ok(data::<super::EntryManifest>(slf)?.made_for(platform).into())
        }

        // Returns: Whether the pin moved on since this entry's parts for ``platform`` were made: it has a build
        //   for that Mac or Windows platform, recorded for another pin than this one.
        fn behind_on(slf: &Bound<'_, Self>, platform: &str) -> PyResult<bool> {
            let it = data::<super::EntryManifest>(slf)?;
            let made = it.made_for(platform);
            // (Its platforms as Python has them: a class made from this one may say others.)
            let on = slf.getattr("platforms")?.contains(platform)?;
            Ok(on && !made.is_empty() && made != it.upstream.short_pin())
        }

        // Returns: Whether a run of entry point ``point`` (any of them when None) shows the person a live preview:
        //   the servers it starts in its jail (sandbox.preview), or the terminal it opens (EntryPoint.terminal).
        #[pyo3(signature = (point=None))]
        fn shows_preview(slf: &Bound<'_, Self>, point: Option<&Bound<'_, PyAny>>) -> PyResult<bool> {
            let it = data::<super::EntryManifest>(slf)?;
            Ok(it.sandbox.preview
                || match point {
                    Some(p) => p.getattr("terminal")?.is_truthy()?,
                    None => it.entry_points.iter().any(|p| p.terminal),
                })
        }

        // Returns: The exception for ``connection`` on ``compute``, or None.
        fn exception(slf: &Bound<'_, Self>, connection: &str, compute: &str) -> PyResult<Py<PyAny>> {
            let it = data::<super::EntryManifest>(slf)?;
            let is = |x: &&std::sync::Arc<super::SupportException>| {
                *x.connection == *connection && x.compute.iter().any(|c| **c == *compute)
            };
            it.exceptions.iter().find(is).cloned().give(slf.py())
        }

        // The exact pin people are shown and runs record: the upstream commit, or for a binary-pinned program its
        // version.
        #[getter]
        fn pin(slf: &Bound<'_, Self>) -> PyResult<String> {
            let up = &data::<super::EntryManifest>(slf)?.upstream;
            Ok(if up.commit.is_empty() { &up.tag } else { &up.commit }.to_string())
        }
    }
}

impl Upstream {
    pub fn short_pin(&self) -> &str {
        if self.commit.is_empty() {
            &self.tag
        } else {
            let end = self.commit.char_indices().nth(12);
            &self.commit[..end.map_or(self.commit.len(), |(i, _)| i)]
        }
    }
}

impl EntryManifest {
    pub fn made_for(&self, platform: &str) -> &str {
        match &self.upstream.other_systems {
            _ if platform.starts_with("linux-") => "",
            PinOrPins::One(pin) => pin,
            PinOrPins::Each(pins) => pins.get(platform).map_or("", |p| &**p),
        }
    }
}

type Given = PyResult<Py<PyAny>>;

// Returns: ``a | b``, as Python writes a type.
fn either(py: Python<'_>, a: Py<PyAny>, b: Py<PyAny>) -> Given {
    Ok(a.bind(py).bitor(b)?.unbind())
}

fn key(name: &str) -> Loc {
    Loc::Key(name.into())
}

// One pin for every other system, or one for each.
#[derive(Clone, PartialEq)]
pub enum PinOrPins {
    One(Str),
    Each(Map<Str>),
}

impl Start<&str> for PinOrPins {
    fn start(from: &str) -> Self {
        PinOrPins::One(from.into())
    }
}

impl Kind for PinOrPins {
    fn anew(&self, texts: &mut Texts) -> Self {
        match self {
            PinOrPins::One(pin) => PinOrPins::One(pin.anew(texts)),
            PinOrPins::Each(pins) => PinOrPins::Each(pins.anew(texts)),
        }
    }

    fn read(cx: &mut Cx, given: &Value, limits: Bounds) -> PyResult<Option<Self>> {
        if matches!(given, Value::Map(_)) {
            let mut own = Cx::default();
            if let Some(made) = Map::read(&mut own, given, limits)? {
                return Ok(Some(PinOrPins::Each(made)));
            }
        }
        let one = cx.at(key("str"), |cx| Str::read(cx, given, limits))?;
        if one.is_some() {
            return Ok(one.map(PinOrPins::One));
        }
        let each = cx.at(key("dict[str,str]"), |cx| Map::read(cx, given, limits))?;
        Ok(each.map(PinOrPins::Each))
    }

    fn give(&self, py: Python<'_>) -> Given {
        match self {
            PinOrPins::One(pin) => pin.give(py),
            PinOrPins::Each(pins) => pins.give(py),
        }
    }

    fn typing(py: Python<'_>) -> Given {
        either(py, Str::typing(py)?, Map::<Str>::typing(py)?)
    }
}

// A file of an optional data set: a pinned download, or a gated repository's file.
#[derive(Clone, PartialEq)]
pub enum DataFile {
    Plain(Arc<Download>),
    Hub(Arc<HubFile>),
}

impl DataFile {
    pub fn plain(&self) -> Option<&Download> {
        match self {
            DataFile::Plain(d) => Some(d),
            DataFile::Hub(_) => None,
        }
    }

    pub fn hub(&self) -> Option<&HubFile> {
        match self {
            DataFile::Plain(_) => None,
            DataFile::Hub(h) => Some(h),
        }
    }

    pub fn to(&self) -> &str {
        match self {
            DataFile::Plain(d) => &d.to,
            DataFile::Hub(h) => &h.to,
        }
    }

    pub fn is_file(&self) -> bool {
        self.plain().is_none_or(|d| &*d.unpack == "file")
    }
}

impl Kind for DataFile {
    fn anew(&self, texts: &mut Texts) -> Self {
        match self {
            DataFile::Plain(d) => DataFile::Plain(d.anew(texts)),
            DataFile::Hub(h) => DataFile::Hub(h.anew(texts)),
        }
    }

    fn read(cx: &mut Cx, given: &Value, limits: Bounds) -> PyResult<Option<Self>> {
        let before = cx.problems.len();
        let plain = key("function-after[_where(), Download]");
        if let Some(made) = cx.at(plain, |cx| Arc::<Download>::read(cx, given, limits))? {
            return Ok(Some(DataFile::Plain(made)));
        }
        let hub = key("function-after[_sound(), HubFile]");
        let Some(made) = cx.at(hub, |cx| Arc::<HubFile>::read(cx, given, limits))? else {
            return Ok(None);
        };
        cx.problems.truncate(before);
        Ok(Some(DataFile::Hub(made)))
    }

    fn give(&self, py: Python<'_>) -> Given {
        match self {
            DataFile::Plain(d) => d.give(py),
            DataFile::Hub(h) => h.give(py),
        }
    }

    fn dump(&self, py: Python<'_>, how: How) -> Given {
        match self {
            DataFile::Plain(d) => d.dump(py, how),
            DataFile::Hub(h) => h.dump(py, how),
        }
    }

    fn typing(py: Python<'_>) -> Given {
        let hub = HubFile::class(py).into_any().unbind();
        either(py, Download::class(py).into_any().unbind(), hub)
    }
}

// How many connections a run may hold: 1 or 2.
#[derive(Clone, Copy, PartialEq)]
pub struct OneOrTwo(pub i64);

impl Start<i64> for OneOrTwo {
    fn start(from: i64) -> Self {
        OneOrTwo(from)
    }
}

impl Kind for OneOrTwo {
    fn read(cx: &mut Cx, given: &Value, _limits: Bounds) -> PyResult<Option<Self>> {
        Ok(match given {
            Value::Int(n @ 1..=2) => Some(OneOrTwo(*n)),
            _ => match asked(cx, given, "one or two", &[])? {
                Some(Value::Int(n)) => Some(OneOrTwo(n)),
                _ => None,
            },
        })
    }

    fn give(&self, py: Python<'_>) -> Given {
        self.0.give(py)
    }

    fn typing(py: Python<'_>) -> Given {
        let literal = py.import("typing")?.getattr("Literal")?;
        Ok(literal.get_item((1, 2))?.unbind())
    }
}
