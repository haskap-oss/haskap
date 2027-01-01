// harness/platform/shared/native/src/entries/manifest_checks.rs
// Purpose: What a manifest is refused for beside its fields' types (entries/manifest.rs): each part's own
//   checks, in the words a person who writes an entry reads, and what the parts must have of each other.
// Used by: entries/manifest.rs.

use pyo3::exceptions::{PyAttributeError, PyTypeError};
use pyo3::prelude::*;

use super::manifest::*;
use super::overlaps;
use super::rules::{
    CUDA, DAY, HUB, HUB_FILE, HUB_REF, IMAGE, PYTHON, SHARED_LIBRARY, escapes, first, hex, inside,
    is_below, is_variable, line, list, name, named, normal, own_parts, repr, says, sorted, twice,
};
use super::{areas, injection, signal_rules};
use crate::bad;
use crate::model::{Bad, Keyed, List, Map, Model, OneOf, Sound, Str, Value};
use crate::py::words;

const MODULE: &str = "harness.entries.manifest";

// The computers a release is pinned for: operating system and processor (harness.entries.install.platform_key).
pub const PLATFORMS: [&str; 6] = [
    "linux-x64",
    "linux-arm64",
    "darwin-x64",
    "darwin-arm64",
    "windows-x64",
    "windows-arm64",
];

// Every control each entry must deliver, and the mechanisms an adapter may deliver it by.
pub const DELIVERY: [(&str, &[&str]); 7] = [
    // Hold the entry's model requests at the proxy and stop its process group.
    ("pause", &["proxy-hold-and-stop"]),
    // After a stop: start again from a clean copy of the workspace, or continue the entry's own session.
    ("resume", &["restart", "session"]),
    // Web search: blocked entirely (no search hosts, provider-hosted search refused), or every search recorded
    // in the run's Activity with its query and results, with no search limit (Haskap's search service, and the
    // provider's own web_search where the manifest allows it: harness.entries.search_service). It was
    // "search_cap" (blocked or run-limit) until web search lost its search limit (the owner's decision,
    // 2026-11-20).
    ("search", &["blocked", "recorded"]),
    // A command's check before it runs: the entry's own pre-tool hooks, a shell or environment class the entry
    // is configured to use, or kernel-level execve audit; "no-commands" for an entry that runs none.
    (
        "risky_commands",
        &["hooks", "environment-shim", "execve-audit", "no-commands"],
    ),
    // Results are checked by their output kind (harness.entries.kinds), the same for every entry.
    ("result_checks", &["by-output-kind"]),
    // The approval mode (chosen by the composer's send button) decides; real-world actions always ask.
    ("approval", &["settings-mode"]),
    // Repository link, licence and pinned version on the run graph.
    ("credit", &["graph-node"]),
];

// The kinds of connection an entry's model traffic must work on, and how it does: a provider's API key,
// OpenRouter, a local model, and each plan Haskap signs in to (Claude through Claude Code, ChatGPT through
// Codex, Kimi Code through its CLI, the GLM Coding Plan through Claude Code, GitHub Copilot through the GitHub
// Copilot CLI).
pub const CONNECTIONS: [&str; 9] = [
    "api_key",
    "openrouter",
    "local",
    "claude_sub",
    "chatgpt_sub",
    "kimi_sub",
    "glm_sub",
    "copilot_sub",
    "antigravity_sub",
];

fn strs(all: &List<Str>) -> impl DoubleEndedIterator<Item = &str> + Clone {
    all.iter().map(|x| &**x)
}

fn known(plat: &str) -> bool {
    PLATFORMS.contains(&plat)
}

fn platforms() -> String {
    PLATFORMS.join(", ")
}

// Returns: The names of ``all`` that are no platform.
fn unknown<'a>(all: impl IntoIterator<Item = &'a str>) -> Vec<&'a str> {
    all.into_iter().filter(|p| !known(p)).collect()
}

// Returns: This computer's platform, as harness.entries.manifest names it when it is asked.
fn here() -> PyResult<String> {
    Python::attach(|py| py.import(MODULE)?.call_method0("_platform_key")?.extract())
}

// Returns: ``name`` of Python module ``module``, as it is now.
fn from<'py>(py: Python<'py>, module: &str, name: &str) -> PyResult<Bound<'py, PyAny>> {
    py.import(module)?.getattr(name)
}

// Returns: Those of ``all`` that ``name`` of module ``module`` (a set or a dict) does not have.
fn missing<'a>(all: &'a List<Str>, module: &str, name: &str) -> PyResult<Vec<&'a str>> {
    Python::attach(|py| {
        let held = from(py, module, name)?;
        let mut out = Vec::new();
        for x in strs(all) {
            if !held.contains(x)? {
                out.push(x);
            }
        }
        Ok(out)
    })
}

// Returns: ``value`` as Python's repr() writes it.
fn said(value: &Value) -> PyResult<String> {
    if let Some(t) = value.text() {
        return Ok(repr(t));
    }
    Python::attach(|py| value.object(py)?.repr()?.extract())
}

// Returns: The name of ``value``'s type in Python.
fn kind(value: &Value) -> PyResult<String> {
    Python::attach(|py| value.object(py)?.get_type().name()?.extract())
}

// ------------------------------------------------------------------ where it comes from

pub fn upstream_repo(v: &Str) -> Sound {
    if !v.starts_with("https://") {
        bad!("upstream.repo must be an https URL");
    }
    Ok(())
}

pub fn upstream_commit(v: &Str) -> Sound {
    // "" only for a proprietary binary pinned by its hash (coherent).
    if !v.is_empty() && !hex(line(v), 40) {
        bad!("upstream.commit must be a full 40-character commit id");
    }
    Ok(())
}

pub fn other_systems(v: &PinOrPins) -> Sound {
    if let PinOrPins::Each(pins) = v {
        let odd = |p: &&str| !known(p) || p.starts_with("linux-");
        let wrong: Vec<&str> = pins.keys().filter(odd).collect();
        if !wrong.is_empty() || pins.values().any(|x| x.is_empty()) {
            let which = if wrong.is_empty() {
                "an empty one".into()
            } else {
                wrong.join(", ")
            };
            bad!(
                "upstream.other_systems gives a pin for each Mac or Windows platform it names (not {which})"
            );
        }
    }
    Ok(())
}

pub fn source_path(v: &Str) -> Sound {
    // catalog_upstream/ for a free licence, nonfree_upstream/ for one that is not (entries/areas.rs; coherent
    // checks which).
    if escapes(v) || !(v.starts_with("catalog_upstream/") || v.starts_with("nonfree_upstream/")) {
        bad!(
            "source.path must be catalog_upstream/<name> (or nonfree_upstream/<name> for a non-free licence) inside the checkout"
        );
    }
    Ok(())
}

impl Model for Upstream {}
impl Model for Source {}

// ------------------------------------------------------------------ what is installed

pub fn download_url(v: &Str) -> Sound {
    if !v.starts_with("https://") {
        bad!("a release download must be an https URL");
    }
    Ok(())
}

pub fn download_sha(v: &Str) -> Sound {
    if !hex(line(v), 64) {
        bad!("a release download needs its sha256 (64 lower-case hex digits)");
    }
    Ok(())
}

// What only Windows unpacks (a download's ``unpack``): an NSIS installer and a 7z archive (by the pinned 7-Zip)
// and a Windows Installer package (by the pinned lessmsi), each in its sandbox.
pub const WINDOWS_PACKED: [&str; 3] = ["nsis", "7z", "msi"];
// What only a Mac unpacks: a disk image, opened by macOS's own hdiutil.
pub const MAC_PACKED: [&str; 1] = ["dmg"];

impl Model for Download {
    fn check(&self) -> Sound {
        let one = matches!(&*self.unpack, "file" | "gz");
        if one || !self.to.is_empty() {
            inside(&self.to, "a download's 'to'")?;
        }
        if one && self.strip != 0 {
            bad!("only an archive's folders can be stripped");
        }
        if !self.only.is_empty() {
            if one {
                bad!("only an archive's members can be chosen ('only')");
            }
            for member in &self.only {
                inside(member, "a download's 'only' member")?;
            }
        }
        if !self.skip.is_empty() && one {
            bad!("only an archive's members can be left out ('skip')");
        }
        if WINDOWS_PACKED.contains(&&*self.unpack) && !self.member.is_empty() {
            bad!("a Windows installer ('nsis', 'msi') or a 7z archive has no 'member' to unpack");
        }
        if MAC_PACKED.contains(&&*self.unpack) && !self.member.is_empty() {
            bad!("a macOS disk image ('dmg') has no 'member' to unpack");
        }
        if self.debs && !matches!(&*self.unpack, "tar.gz" | "tar.xz") {
            bad!("a download of Debian packages ('debs') is a tar.gz or tar.xz");
        }
        if !self.member.is_empty() {
            let ends = [".tar.xz", ".tar.gz", ".tar.zst"];
            if &*self.unpack != "zip" || !ends.iter().any(|e| self.member.ends_with(e)) {
                bad!("a download's 'member' is a .tar.xz, .tar.gz or .tar.zst inside a zip");
            }
            inside(&self.member, "a download's 'member'")?;
        }
        Ok(())
    }
}

impl Model for HubFile {
    fn check(&self) -> Sound {
        if !HUB_FILE.is(&self.url)? || !hex(&self.oid, 40) {
            bad!(
                "a gated Hub file is a huggingface.co resolve URL at a commit with its git object id: {}",
                repr(&self.url)
            );
        }
        inside(&self.to, "a gated Hub file's 'to'")
    }
}

impl Model for OptionalData {
    fn check(&self) -> Sound {
        let strange = sorted(unknown(strs(&self.platforms)));
        if !strange.is_empty() {
            bad!(
                "an optional data set names unknown platforms {}",
                list(strange)
            );
        }
        let gated: Vec<&HubFile> = self.files.iter().filter_map(DataFile::hub).collect();
        if !gated.is_empty()
            && (self.account.is_empty() || self.hub.is_empty() || gated.len() != self.files.len())
        {
            bad!(
                "an optional data set of gated Hub files names the account that fetches them and its hub, and has no other files"
            );
        }
        if !self.account.is_empty() && gated.is_empty() {
            bad!("an optional data set's account fetches gated Hub files");
        }
        let (repo, commit) = self.hub.split_once('@').unwrap_or((&self.hub, ""));
        let start = format!("https://huggingface.co/{repo}/resolve/{commit}/");
        for f in gated {
            if !f.url.starts_with(&start) {
                bad!(
                    "a gated Hub file is of the set's hub {}: {}",
                    self.hub,
                    f.url
                );
            }
        }
        let is_plain = |p: &&str| self.files.iter().any(|d| d.is_file() && d.to() == *p);
        let stray: Vec<&str> = strs(&self.programs).filter(|p| !is_plain(p)).collect();
        if !stray.is_empty() {
            bad!(
                "an optional data set's programs are its plain files: {}",
                list(stray)
            );
        }
        for d in self.files.iter().filter_map(DataFile::plain) {
            // (``member``: an archive inside one, as the FFmpeg wheel carries its programs.)
            let kinds = ["file", "zip", "tar.gz", "tar.xz", "deb"];
            if !kinds.contains(&&*d.unpack)
                || d.debs
                || (!d.member.is_empty() && &*d.unpack != "zip")
                || d.to.is_empty()
                || d.to.starts_with('/')
                || d.to.split('/').any(|p| p == "..")
            {
                bad!(
                    "an optional data set's files are plain files or archives (zip, tar.gz, tar.xz, deb) at a path inside it"
                );
            }
        }
        if !self.hub.is_empty() && !HUB.is(&self.hub)? {
            bad!(
                "an optional data set's hub is <org>/<repo>@<commit>: {}",
                repr(&self.hub)
            );
        }
        if !HUB_REF.is(&self.hub_ref)?
            || self.hub_ref.contains("..")
            || (&*self.hub_ref != "main" && self.hub.is_empty())
        {
            bad!(
                "an optional data set's hub_ref is a tag or branch name of its hub: {}",
                repr(&self.hub_ref)
            );
        }
        Ok(())
    }
}

impl Model for PyEnvironment {
    fn check(&self) -> Sound {
        let later = !self.gpu.is_empty() || !self.with_data.is_empty();
        if !self.cuda.is_empty() && !(later && !self.builds.is_empty() && CUDA.is(&self.cuda)?) {
            bad!(
                "an environment's cuda is a CUDA version (\"11.7\") for the builds of a GPU environment (gpu: nvidia) or one installed with an optional data set (with_data)"
            );
        }
        for (what, v) in [
            ("lockfile", &self.lockfile),
            ("builds", &self.builds),
            ("build_requirements", &self.build_requirements),
        ] {
            if !v.is_empty() {
                inside(v, &format!("an environment's {what}"))?;
            }
        }
        if self.moving && (self.builds.is_empty() || self.layered || later) {
            bad!("an environment whose file moves on (moving) is one of its own with builds");
        }
        if !self.build_requirements.is_empty() && self.builds.is_empty() {
            bad!("an environment's build_requirements are for its builds");
        }
        if !self.build_path.is_empty() && self.builds.is_empty() {
            bad!("an environment's build_path is for its builds");
        }
        for folder in &self.build_path {
            inside(folder, "an environment's build_path folder")?;
        }
        if self.layered && !self.python.is_empty() {
            bad!("a layered environment runs on the main one's Python");
        }
        for lib in &self.preload {
            let (place, rest) = lib.split_once('/').unwrap_or((lib, ""));
            if !matches!(place, "{prefix}" | "{site}" | "{install}")
                || rest.is_empty()
                || own_parts(rest).any(|p| p == "..")
                || !SHARED_LIBRARY.is(rest)?
                || !rest.contains(".so")
            {
                bad!(
                    "an environment's preload is a shared library under {{prefix}}/, {{site}}/ or {{install}}/: {}",
                    repr(lib)
                );
            }
            if place == "{install}" && !later {
                bad!(
                    "an environment preloads from {{install}}/ only when it is installed in place later (gpu or with_data)"
                );
            }
        }
        if !self.python.is_empty() && !PYTHON.is(&self.python)? {
            bad!(
                "an environment's python is a version such as 3.12: {}",
                repr(&self.python)
            );
        }
        Ok(())
    }
}

impl Model for NodeBuild {
    fn check(&self) -> Sound {
        inside(&self.to, "install.node_builds to")?;
        inside(&self.lockfile, "install.node_builds lockfile")?;
        if escapes(&self.source) {
            bad!(
                "install.node_builds source must be inside the source: {}",
                repr(&self.source)
            );
        }
        if name(&self.lockfile) != "package-lock.json" {
            bad!("install.node_builds lockfile names a package-lock.json");
        }
        if self.run.is_empty() || self.makes.is_empty() {
            bad!("install.node_builds names the scripts it runs and what they make");
        }
        for m in &self.makes {
            inside(m, "install.node_builds makes")?;
        }
        Ok(())
    }
}

// Returns: Whether every one of ``steps`` is a program by its name alone, with its arguments.
fn by_name<'a>(steps: impl IntoIterator<Item = &'a List<Str>>) -> bool {
    let sound = |s: &List<Str>| s.first().is_some_and(|program| !program.contains('/'));
    steps.into_iter().all(sound)
}

impl Model for BunBuild {
    fn check(&self) -> Sound {
        if self.installed {
            inside(&self.source, "install.bun_builds source")?;
            if self.source != self.to {
                bad!("an installed bun build is built where it is: to is its source");
            }
        }
        inside(&self.to, "install.bun_builds to")?;
        inside(&self.bun, "install.bun_builds bun")?;
        if escapes(&self.source) {
            bad!(
                "install.bun_builds source must be inside the source: {}",
                repr(&self.source)
            );
        }
        let strange = unknown(self.platform_steps.keys());
        if !strange.is_empty() {
            bad!(
                "unknown install.bun_builds platform_steps platforms {}",
                list(strange)
            );
        }
        let extra = self.platform_steps.values().flat_map(|s| s.iter());
        let all = self.steps.iter().chain(extra);
        if self.steps.is_empty() || !by_name(all.clone()) {
            bad!("install.bun_builds steps are commands found on its PATH, by name");
        }
        if self.makes.is_empty() {
            bad!("install.bun_builds names what it makes");
        }
        for m in &self.makes {
            inside(m, "install.bun_builds makes")?;
        }
        for a in all.flat_map(strs).filter(|a| a.contains("{adapter}")) {
            let Some(file) = a.strip_prefix("{adapter}/") else {
                bad!("install.bun_builds names an adapter file as {{adapter}}/<file>");
            };
            inside(file, "install.bun_builds adapter file")?;
        }
        Ok(())
    }
}

// What a build's env (Build.env) may never set: where the build's programs, packages and settings come from,
// and Haskap's own offline switches.
const BUILD_ENV_REFUSED: [&str; 17] = [
    "PATH",
    "HOME",
    "TMPDIR",
    "SHELL",
    "ENV",
    "BASH_ENV",
    "CI",
    "DO_NOT_TRACK",
    "LANG",
    "PYTHONPATH",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
];

fn starts(name: &str, with: &[&str]) -> bool {
    with.iter().any(|w| name.starts_with(w))
}

fn ends(name: &str, with: &[&str]) -> bool {
    with.iter().any(|w| name.ends_with(w))
}

// Returns: The tools of ``tools`` that config/toolchains.yaml does not pin.
fn not_pinned(tools: &List<Str>) -> PyResult<Vec<&str>> {
    if tools.is_empty() {
        return Ok(Vec::new());
    }
    missing(tools, "harness.runtime.toolchains", "PINNED_TOOLS")
}

impl Model for Build {
    fn check(&self) -> Sound {
        inside(&self.source, "a build's source")?;
        for a in &self.adapter_files {
            inside(a, "a build's adapter file")?;
        }
        let mut words = self.steps.iter().flat_map(strs);
        let names = |v: &str| v.contains("{adapter}");
        if self.adapter_files.is_empty()
            && (words.any(names) || self.env.values().any(|v| names(v)))
        {
            bad!("a build names {{adapter}} only with the adapter_files it is given");
        }
        for p in self.path.iter().chain(&self.makes) {
            inside(p, "a build's path or what it makes")?;
        }
        let strange = not_pinned(&self.toolchains)?;
        if !strange.is_empty() || twice(&self.toolchains) {
            bad!(
                "a build's toolchains name pinned tools once each: {}",
                list(strange)
            );
        }
        if self.steps.is_empty() || !by_name(&self.steps) {
            bad!("a build's steps are commands found on its PATH, by name");
        }
        if self.makes.is_empty() {
            bad!("a build names what it makes, so a build that made nothing fails");
        }
        for name in self.env.keys() {
            if !is_variable(name)
                || BUILD_ENV_REFUSED.contains(&name)
                || starts(name, &["LD_", "DYLD_", "HASKAP_", "PYTHON"])
            {
                bad!(
                    "a build's env may not set {}: it would change where its programs, packages or settings come from",
                    repr(name)
                );
            }
        }
        Ok(())
    }
}

impl Model for Acceptance {
    fn check(&self) -> Sound {
        inside(&self.file, "install.accept.file")?;
        if !hex(&self.sha256, 64) || !says(&self.title) {
            bad!("install.accept names the licence's title and its text's sha256");
        }
        Ok(())
    }
}

pub fn install_tools(v: &List<Str>) -> Sound {
    let strange = not_pinned(v)?;
    if !strange.is_empty() || twice(v) {
        bad!(
            "install.toolchains names pinned tools once each: {}",
            list(strange)
        );
    }
    Ok(())
}

// Returns: The items Python goes over in ``value``. Errors: TypeError for what has none.
fn walked(value: &Value) -> Result<Vec<Value>, Bad> {
    Ok(match value {
        Value::Map(rows) => rows.iter().map(|(k, _)| k.clone()).collect(),
        Value::Text(t) => t
            .chars()
            .map(|c| Value::Text(c.to_string().as_str().into()))
            .collect(),
        Value::List(l) | Value::Tuple(l) => l.to_vec(),
        other => {
            let what = kind(other)?;
            return Err(PyTypeError::new_err(format!("'{what}' object is not iterable")).into());
        }
    })
}

// Returns: The names in ``value`` (Python's own list of them, written out) that are no platform, "" for none.
fn strange_platforms(value: &Value) -> Result<String, Bad> {
    let mut out = Vec::new();
    for p in walked(value)? {
        if !p.text().is_some_and(known) {
            out.push(said(&p)?);
        }
    }
    Ok(if out.is_empty() {
        String::new()
    } else {
        format!("[{}]", out.join(", "))
    })
}

impl Model for Install {
    // Returns: ``given`` with every platform's method named (``method``, as declared, for those it leaves out)
    //   and this platform's as its ``method``; unchanged without one.
    fn before(given: &Value) -> Result<Option<Value>, Bad> {
        let Some(methods) = given.get("platform_method") else {
            return Ok(None);
        };
        if !methods.truthy()? {
            return Ok(None);
        }
        let strange = strange_platforms(methods)?;
        if !strange.is_empty() {
            bad!("install.platform_method names unknown platforms {strange}");
        }
        if methods.map().is_none() {
            let what = kind(methods)?;
            let why = format!("'{what}' object has no attribute 'get'");
            return Err(PyAttributeError::new_err(why).into());
        }
        let own = given.get("method").cloned().unwrap_or(Value::Null);
        let of = |p: &str| methods.get(p).unwrap_or(&own).clone();
        let every = PLATFORMS.map(|p| (Value::Text(p.into()), of(p)));
        let here = here()?;
        if !known(&here) {
            return Err(pyo3::exceptions::PyKeyError::new_err(here).into());
        }
        let every = Value::Map(every.into());
        let made = given.with("platform_method", every);
        Ok(Some(made.with("method", of(&here))))
    }

    fn check(&self) -> Sound {
        for (plat, by_machine) in self.emulators.iter() {
            if !known(plat) || !plat.starts_with("linux-") {
                bad!("install.emulators names a Linux platform: {}", repr(plat));
            }
            for (machine, program) in by_machine.iter() {
                let own = match machine {
                    "x86_64" => "-x64",
                    "aarch64" => "-arm64",
                    _ => "",
                };
                if plat.ends_with(own) {
                    bad!(
                        "install.emulators: {} on {plat} is not another machine (x86_64 or aarch64)",
                        repr(machine)
                    );
                }
                inside(program, "install.emulators program")?;
            }
        }
        let method = &*self.method;
        let (release, locked) = (method == "release", !self.lockfile.is_empty());
        if matches!(method, "pip-venv" | "npm-ci") && !locked {
            bad!("install.method {method} needs a lockfile");
        }
        if !self.source_build_requirements.is_empty() && self.source_builds.is_empty() {
            bad!("install.source_build_requirements are for its source_builds");
        }
        // A release's Python environment holds its lockfile's packages; its pinned source is read where it is,
        // never installed as a package (it is the release's, not a project the installer could build).
        if release && locked && &*self.source_use != "path" {
            bad!(
                "a release with a lockfile runs its source from where it is: install.source_use: path"
            );
        }
        for v in [&self.source_builds, &self.source_build_requirements] {
            if !v.is_empty() {
                inside(v, "install.source_builds")?;
            }
        }
        let python = method == "pip-venv" || (release && locked);
        if !self.source_builds.is_empty() && !python {
            bad!(
                "install.source_builds are for install.method pip-venv or a release with a lockfile"
            );
        }
        if !self.environments.is_empty() {
            if !python {
                bad!(
                    "install.environments are for install.method pip-venv or a release with a lockfile"
                );
            }
            let odd = |n: &&str| !named(n, "a-z0-9", "a-z0-9-", 32);
            let odd: Vec<&str> = self.environments.keys().filter(odd).collect();
            if !odd.is_empty() {
                bad!(
                    "install.environments names {} are not folder names",
                    list(odd)
                );
            }
            let with: Vec<&PyEnvironment> = self
                .environments
                .values()
                .filter(|e| !e.with_data.is_empty())
                .map(|e| &**e)
                .collect();
            let stray = with.iter().map(|e| &*e.with_data);
            let stray = sorted(stray.filter(|d| !self.optional_data.has(d)));
            if !stray.is_empty() {
                bad!(
                    "install.environments' with_data names optional data it does not have: {}",
                    list(stray)
                );
            }
            if with.iter().any(|e| e.layered) {
                bad!(
                    "an environment installed with an optional data set is not a layer over the main one"
                );
            }
        }
        if release && locked && self.python.is_empty() {
            bad!("a release's Python environment needs a pinned python version");
        }
        if method == "pip-venv" && self.python.is_empty() {
            bad!("install.method pip-venv needs a pinned python version");
        }
        if method == "binary" && self.toolchain.is_empty() {
            bad!("install.method binary needs the toolchain it is pinned in");
        }
        if !self.build.is_empty() && method != "npm-ci" {
            bad!("install.build is for install.method npm-ci only");
        }
        // The platforms it is a release on (its method there; every platform for a release).
        let releasing = |p: &str| self.method_on(p) == "release";
        if release || PLATFORMS.iter().any(|p| releasing(p)) {
            let on = self.release_platforms();
            if on.is_empty() {
                bad!("install.method release needs a download for a platform");
            }
            let stray = self.release.keys().filter(|p| known(p) && !releasing(p));
            let stray: Vec<&str> = stray.collect();
            if !stray.is_empty() {
                bad!(
                    "install.release names platforms not installed as a release there (install.platform_method): {}",
                    list(stray)
                );
            }
            let strange = unknown(on.iter().copied());
            if !strange.is_empty() {
                bad!(
                    "unknown release platforms {} (known: {})",
                    list(strange),
                    platforms()
                );
            }
            inside(&self.program, "install.program")?;
            let none = |all: Vec<&str>, what: &str| -> Sound {
                let stray: Vec<&str> = all.into_iter().filter(|p| !on.contains(p)).collect();
                if !stray.is_empty() {
                    bad!(
                        "install.{what} names platforms with no release: {}",
                        list(stray)
                    );
                }
                Ok(())
            };
            none(self.programs.keys().collect(), "programs")?;
            for p in self.programs.values() {
                inside(p, "install.programs")?;
            }
            none(self.extra.keys().collect(), "extra")?;
            none(self.builds.keys().collect(), "builds")?;
        } else if !self.release.is_empty()
            || !self.program.is_empty()
            || !self.programs.is_empty()
            || !self.node_lockfile.is_empty()
            || !self.builds.is_empty()
            || !self.bun_builds.is_empty()
        {
            bad!(
                "release, program, node_lockfile, builds and bun_builds are for install.method release only"
            );
        } else if !self.extra.is_empty() && !matches!(method, "pip-venv" | "npm-ci") {
            bad!("extra is for install.method release, pip-venv and npm-ci only");
        } else if !self.extra.is_empty() {
            // A pip-venv or npm-ci entry's files for one platform each (its browser, its Node): the platforms
            // it names are the ones it runs on.
            let strange = unknown(self.extra.keys());
            if !strange.is_empty() {
                bad!("unknown install.extra platforms {}", list(strange));
            }
        } else if !self.data.is_empty() && !matches!(method, "pip-venv" | "npm-ci") {
            bad!("data is for install.method release, pip-venv and npm-ci only");
        }
        // A Windows installer and a 7z archive are unpacked on Windows alone (by the pinned 7-Zip or lessmsi, in
        // its sandbox); a disk image is opened on a Mac alone (by its own hdiutil).
        let elsewhere = |packed: &[&str], system: &str| -> (Vec<&str>, bool) {
            let is = |d: &Download| packed.contains(&&*d.unpack);
            let main = self.release.iter().filter(|(_, d)| is(d));
            let more = self.extra.iter().filter(|(_, ds)| ds.iter().any(|d| is(d)));
            let on = main.map(|(p, _)| p).chain(more.map(|(p, _)| p));
            let stray = sorted(on.filter(|p| !p.starts_with(system)));
            let any = !stray.is_empty() || self.data.iter().any(|d| is(d));
            (stray, any)
        };
        let which = |stray: Vec<&str>| {
            if stray.is_empty() {
                String::new()
            } else {
                format!(": {}", stray.join(", "))
            }
        };
        let (stray, any) = elsewhere(&WINDOWS_PACKED, "windows-");
        if any {
            bad!(
                "a Windows installer ('nsis', 'msi') or a 7z archive is a download for a windows-* platform only{}",
                which(stray)
            );
        }
        let (stray, any) = elsewhere(&MAC_PACKED, "darwin-");
        if any {
            bad!(
                "a macOS disk image ('dmg') is a download for a darwin-* platform only{}",
                which(stray)
            );
        }
        if !self.node_packages.is_empty() {
            inside(&self.node_packages, "install.node_packages")?;
            if name(&self.node_packages) != "package-lock.json" {
                bad!("install.node_packages names a package-lock.json");
            }
            if !matches!(method, "pip-venv" | "release") {
                bad!("install.node_packages is for install.method pip-venv and release only");
            }
        }
        if !self.node_builds.is_empty() && !matches!(method, "pip-venv" | "release") {
            bad!("install.node_builds is for install.method pip-venv and release only");
        }
        if !self.node_lockfile.is_empty() {
            inside(&self.node_lockfile, "install.node_lockfile")?;
            if name(&self.node_lockfile) != "package-lock.json" {
                bad!("install.node_lockfile names a package-lock.json");
            }
        }
        for d in &self.data {
            // Beside the environment, never in it: a data file cannot replace what the lockfile installed.
            if matches!(
                own_parts(&d.to).next(),
                Some("venv" | "node_modules" | "package.json" | "package-lock.json")
            ) {
                bad!(
                    "a data file may not land in {}: that is the installation's own environment",
                    repr(&d.to)
                );
            }
            if d.to.is_empty() && !release {
                bad!("a data file names where it lands in the installation ('to')");
            }
        }
        Ok(())
    }
}

impl Install {
    // Returns: The platforms it is a release on: those of its downloads, or of its builds when it downloads
    //   nothing (a program built on Haskap's own pinned tools alone).
    pub fn release_platforms(&self) -> Vec<&str> {
        if self.release.is_empty() {
            self.builds.keys().collect()
        } else {
            self.release.keys().collect()
        }
    }

    // Returns: Its method on platform ``plat`` (``platform_method``'s, else ``method``).
    pub fn method_on(&self, plat: &str) -> &'static str {
        self.platform_method
            .get(plat)
            .unwrap_or(&self.method)
            .word()
    }
}

// ------------------------------------------------------------------ what it takes and makes

pub fn port_kind(v: &Str) -> Sound {
    let known = Python::attach(|py| {
        let kinds = py.import("harness.entries.kinds")?;
        PyResult::Ok(!kinds.call_method1("get", (&**v,))?.is_none())
    })?;
    if !known {
        bad!("unknown artifact kind {}", repr(v));
    }
    Ok(())
}

impl Model for Port {}
impl Model for PointCheck {}

// The input name reserved for files from the person's Library (harness.record.library_inputs): an entry point
// that declares it ({name: library, kind: files, required: false}) is given the read-only copies of the Library
// items its step takes there, which harness.entries.run binds read-only, outside the working copy, and names in
// the task. Nothing else is ever bound to it (no earlier step's outputs, no documents to work on).
pub const LIBRARY_INPUT: &str = "library";

impl Model for EntryPoint {
    fn check(&self) -> Sound {
        if !self.library_as.is_empty() {
            let kind = |name: &str| self.inputs.iter().rfind(|i| *i.name == *name);
            if kind(LIBRARY_INPUT).is_none()
                || kind(&self.library_as).is_none_or(|i| &*i.kind != "files")
            {
                bad!(
                    "library_as names a files input of an entry point that takes the Library ({LIBRARY_INPUT}), not {}",
                    repr(&self.library_as)
                );
            }
        }
        let id = repr(&self.id);
        let uses = !self.uses.is_empty();
        if u8::from(!self.argv.is_empty()) + u8::from(!self.shim.is_empty()) + u8::from(uses) != 1 {
            bad!("entry point {id} needs exactly one of argv or shim (or, for a skill pack, uses)");
        }
        if self.apple_devices && !uses {
            bad!(
                "entry point {id}: only a skill pack's entry point drives Apple devices (apple_devices)"
            );
        }
        if !self.brief.is_empty() {
            if !uses {
                bad!("entry point {id}: only a skill pack's entry point has a brief of its own");
            }
            inside(&self.brief, &format!("entry point {id}'s brief"))?;
        }
        if !self.controls.is_empty() {
            if uses || self.model != Some(false) {
                bad!(
                    "entry point {id}: only a skill pack's own entry point, which calls no model (model: false), has controls of its own"
                );
            }
            controls(&self.controls)?;
        }
        if self.outputs.is_empty() {
            bad!("entry point {id} produces nothing");
        }
        let lib = self.inputs.iter().find(|p| &*p.name == LIBRARY_INPUT);
        if lib.is_some_and(|l| &*l.kind != "files" || l.required || !l.glob.is_empty()) {
            bad!(
                "entry point {id}: its {} input takes only files from the person's Library: kind files, not required, no glob",
                repr(LIBRARY_INPUT)
            );
        }
        if let Some(check) = &self.check {
            let port = self.outputs.iter().find(|p| p.name == check.findings);
            if port.is_none_or(|p| &*p.kind != "scan-findings" || !p.required) {
                bad!(
                    "entry point {id}: its check's findings must be one of its required outputs, of kind scan-findings"
                );
            }
        }
        if (!self.service_accounts.is_empty()
            || !self.service_name.is_empty()
            || !self.service_does.is_empty())
            && !self.service
        {
            bad!(
                "entry point {id}: service_accounts, service_name and service_does are a service's"
            );
        }
        let one = self.max_connections.is_some_and(|m| m.0 == 1);
        if one != says(&self.one_connection) {
            bad!(
                "entry point {id}: max_connections 1 is declared with one_connection, the plain reason it takes one connection"
            );
        }
        Ok(())
    }
}

// ------------------------------------------------------------------ its models

// The key connections a tool route or an interception may reach (the proxy serves each; "local": the person's
// local model server, on a grant for the local connection), in order.
pub const TOOL_PROVIDERS: [&str; 9] = [
    "anthropic",
    "antigravity",
    "gemini",
    "glm",
    "kimi",
    "local",
    "openai",
    "openrouter",
    "qwen",
];
// The vendor host each intercepted name stands for: its connection and the part of the path before the proxy's
// own (openrouter.ai's /api/v1/chat/completions is the proxy's /chat/completions on an OpenRouter grant).
pub const INTERCEPT_HOSTS: [(&str, (&str, &str)); 8] = [
    ("openrouter.ai", ("openrouter", "/api/v1")),
    ("api.openai.com", ("openai", "/v1")),
    ("api.anthropic.com", ("anthropic", "")),
    ("generativelanguage.googleapis.com", ("gemini", "")),
    // Google Cloud Text-to-Speech, on the Gemini API key (harness.runtime.cloud_tts).
    ("texttospeech.googleapis.com", ("gemini", "")),
    ("api.moonshot.ai", ("kimi", "/v1")),
    // Alibaba Cloud's DashScope (Qwen), its OpenAI-compatible mode, on the Qwen API key.
    (
        "dashscope-intl.aliyuncs.com",
        ("qwen", "/compatible-mode/v1"),
    ),
    // (Its China host, for a tool that knows it alone: the key's own region is what answers.)
    ("dashscope.aliyuncs.com", ("qwen", "/compatible-mode/v1")),
];
// What a tool route's variables may never be: where programs, libraries and settings come from, Haskap's own, a
// way out.
pub const TOOL_ENV_REFUSED: [&str; 8] = [
    "PATH",
    "HOME",
    "TMPDIR",
    "SHELL",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "PYTHONPATH",
    "NODE_OPTIONS",
];
// The sign-in plans whose own client answers a tool route's calls of the plan's family (ToolRoute.plan), by the
// plan's connection kind.
pub const PLAN_FAMILY: [(&str, &str); 3] = [
    ("claude_sub", "anthropic"),
    ("chatgpt_sub", "openai"),
    ("antigravity_sub", "antigravity"),
];
// The hosts of the model providers Haskap connects to. An entry's model requests go only through Haskap's proxy
// (on its grant, under the run's limits), so no entry may name one of these in network.hosts to reach it
// directly.
pub const MODEL_HOSTS: [&str; 22] = [
    "api.openai.com",
    "chatgpt.com",
    "api.anthropic.com",
    "claude.ai",
    "platform.claude.com",
    "console.anthropic.com",
    "openrouter.ai",
    "api.moonshot.ai",
    "api.moonshot.cn",
    "api.kimi.com",
    "api.kimi.ai",
    "api.z.ai",
    "open.bigmodel.cn",
    "generativelanguage.googleapis.com",
    "texttospeech.googleapis.com",
    "api.mistral.ai",
    "api.deepseek.com",
    "api.x.ai",
    "api.groq.com",
    "api.together.xyz",
    "dashscope-intl.aliyuncs.com",
    "dashscope.aliyuncs.com",
];

impl Model for ModelEnv {}

impl Model for ToolRoute {
    fn check(&self) -> Sound {
        if !TOOL_PROVIDERS.contains(&&*self.provider) {
            bad!(
                "a tool route's provider must be one the proxy serves ({}), not {}",
                TOOL_PROVIDERS.join(", "),
                repr(&self.provider)
            );
        }
        for name in [&self.base_url_env, &self.key_env] {
            if !is_variable(line(name))
                || TOOL_ENV_REFUSED.contains(&&**name)
                || starts(name, &["HASKAP_", "LD_"])
            {
                bad!(
                    "a tool route's variable {} is not one it may set",
                    repr(name)
                );
            }
        }
        if self.base_url_env == self.key_env {
            bad!("a tool route names two variables");
        }
        if &*self.provider == "antigravity" && !self.plan {
            bad!("Antigravity answers a tool route through its own CLI only: plan");
        }
        let families = sorted(PLAN_FAMILY.iter().map(|(_, f)| *f));
        if self.plan && !families.contains(&&*self.provider) {
            bad!(
                "a tool route on a plan reaches a plan's own family ({}), not {}",
                families.join(", "),
                repr(&self.provider)
            );
        }
        Ok(())
    }
}

// Checks that ``routes`` set no variable twice and that each of ``hosts`` is a model provider's that
//   INTERCEPT_HOSTS maps, once.
pub fn model_tools(routes: &List<std::sync::Arc<ToolRoute>>, hosts: &List<Str>) -> Sound {
    if twice(routes.iter().flat_map(|r| [&r.base_url_env, &r.key_env])) {
        bad!("tool_routes set a variable twice");
    }
    if twice(hosts) {
        bad!("intercept names a host twice");
    }
    let stands = |h: &&str| MODEL_HOSTS.contains(h) && INTERCEPT_HOSTS.iter().any(|(i, _)| i == h);
    let strange = sorted(strs(hosts).filter(|h| !stands(h)));
    if !strange.is_empty() {
        bad!(
            "intercept names hosts that are not model providers' Haskap can stand in for ({}): {}",
            sorted(INTERCEPT_HOSTS.iter().map(|(h, _)| *h)).join(", "),
            list(strange)
        );
    }
    Ok(())
}

pub fn connections(v: &Map<OneOf<Connections>>) -> Sound {
    let missing: Vec<&str> = CONNECTIONS.into_iter().filter(|c| !v.has(c)).collect();
    let extra: Vec<&str> = v.keys().filter(|c| !CONNECTIONS.contains(c)).collect();
    if !missing.is_empty() || !extra.is_empty() {
        bad!(
            "models.connections must name exactly {} (missing {}, unknown {})",
            CONNECTIONS.join(", "),
            list(missing),
            list(extra)
        );
    }
    Ok(())
}

impl Model for Models {
    fn check(&self) -> Sound {
        model_tools(&self.tool_routes, &self.intercept)?;
        if &*self.protocol == "none" && !(self.tool_routes.is_empty() && self.intercept.is_empty())
        {
            bad!(
                "an entry that calls no model has no tool routes or interception (they ride on the run's grant)"
            );
        }
        Ok(())
    }
}

// ------------------------------------------------------------------ what it reaches

// The most hosts one entry may reach besides the model proxy.
pub const MAX_HOSTS: usize = 32;

impl Model for InboundPort {
    fn check(&self) -> Sound {
        let sound = self.port_env.strip_suffix("_PORT");
        if !sound.is_some_and(|n| named(n, "A-Z", "A-Z0-9_", 60)) {
            bad!("network.inbound's port_env is an account's ..._PORT variable");
        }
        if !(1024..=65535).contains(&self.port) {
            bad!("network.inbound's port is one from 1024 to 65535");
        }
        Ok(())
    }
}

// Returns: Whether ``host`` is a plain host's name.
pub fn is_host(host: &str) -> bool {
    let host = line(host);
    let Some((labels, last)) = host.rsplit_once('.') else {
        return false;
    };
    host.len() <= 253
        && last.len() >= 2
        && named(last, "a-z", "a-z", 63)
        && labels
            .split('.')
            .all(|l| named(l, "a-z0-9-", "a-z0-9-", 63))
}

pub fn on_request(v: &Map<List<Str>>) -> Sound {
    let filled = |h: &str| {
        let name = h.strip_prefix('{').and_then(|n| n.strip_suffix('}'));
        name.is_some_and(is_variable)
    };
    let mut strange = Vec::new();
    for (account, hosts) in v.iter() {
        for h in strs(hosts) {
            let known = (!account.is_empty() && filled(h))
                || (is_host(h) && !MODEL_HOSTS.contains(&h))
                || Python::attach(|py| {
                    from(py, "harness.entries.way_out", "REQUEST_PATTERNS")?.contains(h)
                })?;
            if !known {
                strange.push(h);
            }
        }
    }
    if !strange.is_empty() {
        bad!(
            "network.on_request names plain hosts, never a model provider's: {}",
            list(strange)
        );
    }
    Ok(())
}

// Returns: Whether ``ports`` are TCP ports other than DNS's, one at least.
fn are_ports(ports: &List<i64>) -> bool {
    !ports.is_empty() && ports.iter().all(|p| (1..=65535).contains(p) && *p != 53)
}

pub fn account_ports(v: &Map<List<i64>>) -> Sound {
    if v.iter()
        .any(|(n, ports)| !is_variable(n) || !are_ports(ports))
    {
        bad!(
            "network.account_ports and sender_account_ports map an account's host variable to the TCP ports (not 53) it may be reached on"
        );
    }
    Ok(())
}

pub fn sender_ports(v: &Map<List<i64>>) -> Sound {
    let is_name = |host: &str| {
        host.rsplit_once('.').is_some_and(|(labels, last)| {
            last.len() >= 2
                && named(last, "a-z", "a-z", usize::MAX)
                && labels
                    .split('.')
                    .all(|l| named(l, "a-z0-9-", "a-z0-9-", usize::MAX))
        })
    };
    if v.iter().any(|(h, ports)| !is_name(h) || !are_ports(ports)) {
        bad!(
            "network.sender_ports maps a host's name to the TCP ports (not 53) its sender reaches it on"
        );
    }
    Ok(())
}

pub fn local_ports(v: &List<i64>) -> Sound {
    if v.iter().any(|p| !(1024..=65535).contains(p)) || twice(v) {
        bad!("network.local_ports are distinct ports from 1024 to 65535");
    }
    Ok(())
}

pub fn hosts(v: &List<Str>) -> Sound {
    let strange: Vec<&str> = strs(v).filter(|h| !is_host(h)).collect();
    if !strange.is_empty() {
        bad!("network.hosts must be plain host names: {}", list(strange));
    }
    if twice(v) {
        bad!("network.hosts names a host twice");
    }
    if v.len() > MAX_HOSTS {
        bad!("network.hosts names more than {MAX_HOSTS} hosts");
    }
    let models = sorted(strs(v).filter(|h| MODEL_HOSTS.contains(h)));
    if !models.is_empty() {
        bad!(
            "network.hosts may not name a model provider's host (model requests go only through Haskap's proxy): {}",
            list(models)
        );
    }
    Ok(())
}

impl Model for Network {}

// ------------------------------------------------------------------ its containers and its jail

pub fn image_assembled(v: &Keyed<OneOf<Assembled>, Str>) -> Sound {
    for path in v.values() {
        let made = normal(path);
        if path.starts_with('/')
            || path.split('/').any(|p| p == "..")
            || made.split('/').next() != Some("adapters")
            || !path.ends_with(".json")
        {
            bad!("sandbox image assembled locks are JSON files under adapters/");
        }
    }
    Ok(())
}

pub fn image_ref(v: &Str) -> Sound {
    if !IMAGE.is(line(v))? || !v.split('/').next().is_some_and(|r| r.contains('.')) {
        bad!(
            "sandbox.image.ref must be registry/repository with no tag (e.g. docker.io/library/python)"
        );
    }
    Ok(())
}

pub fn image_digest(v: &Str) -> Sound {
    if !line(v).strip_prefix("sha256:").is_some_and(|d| hex(d, 64)) {
        bad!("sandbox.image.digest must be sha256:<64 hex digits>");
    }
    Ok(())
}

impl Model for Image {}

// What a stack step's settings may not set: where programs and libraries are found, or Haskap's own.
const STACK_ENV_REFUSED: [&str; 4] = ["PATH", "BASH_ENV", "ENV", "NODE_OPTIONS"];

// Returns: Whether ``name`` is a step name of a service stack ("postgres", "setup").
fn is_step_name(name: &str) -> bool {
    named(line(name), "a-z", "a-z0-9-", 32)
}

// Returns: The hosts of the addresses in ``text``.
fn hosts_in(text: &str) -> PyResult<Vec<String>> {
    if !text.contains("://") {
        return Ok(Vec::new());
    }
    let at = r"(?i)[a-z][a-z0-9+.-]*://(?:[^/@\s]*@)?(\[[^\]]*\]|[^/:?\s]+)";
    Python::attach(|py| {
        py.import("re")?
            .call_method1("findall", (at, text))?
            .extract()
    })
}

impl Model for StackStep {
    fn check(&self) -> Sound {
        let name = &self.name;
        if !is_step_name(name) {
            bad!("stack step {} must be a short lower-case name", repr(name));
        }
        if self.argv.first().is_none_or(|a| a.is_empty()) {
            bad!("stack step {name} names its program");
        }
        let given = [&*self.state, &*self.outputs];
        let bound: Vec<&str> = self
            .mounts
            .keys()
            .chain(self.volumes.keys())
            .chain(given.into_iter().filter(|p| !p.is_empty()))
            .collect();
        for p in std::iter::once(&*self.workdir).chain(bound.iter().copied()) {
            if !p.starts_with('/') || normal(p) != p {
                bad!(
                    "stack step {name}: {} must be an absolute, normal path in its container",
                    repr(p)
                );
            }
        }
        if twice(&bound) {
            bad!("stack step {name} binds two folders at one place");
        }
        for v in self.volumes.values() {
            if !is_step_name(v) {
                bad!(
                    "stack step {name}'s volume {} must be a short lower-case name",
                    repr(v)
                );
            }
        }
        for inside in &bound {
            if matches!(
                inside.split('/').nth(1),
                None | Some("" | "proc" | "dev" | "usr" | "etc" | "bin" | "sbin" | "lib" | "lib64")
            ) {
                bad!(
                    "stack step {name}: {} must be a folder of its own in its container, not a system place",
                    repr(inside)
                );
            }
        }
        for rel in self.mounts.values() {
            inside(rel, &format!("stack step {name}'s mount"))?;
        }
        if !(0..=65535).contains(&self.user) {
            bad!("stack step {name}'s user must be a uid");
        }
        let ready = self.port != 0 || !self.ready_file.is_empty();
        if self.job && ready {
            bad!("stack step {name} is a job: it is done when it ends");
        }
        if !self.job && !ready {
            bad!("stack service {name} says when it is ready (port or ready_file)");
        }
        if self.port != 0 && !(1024..=65535).contains(&self.port) {
            bad!("stack step {name}'s port must be 1024 to 65535");
        }
        if !self.ready_file.is_empty()
            && (!named(&self.ready_file, "A-Za-z0-9", "A-Za-z0-9._-", 64) || self.state.is_empty())
        {
            bad!(
                "stack step {name}'s ready_file is a plain file name in the state folder it is given"
            );
        }
        let refused = |k: &&str| {
            !named(k, "A-Za-z_", "A-Za-z0-9_", 64)
                || STACK_ENV_REFUSED.contains(k)
                || starts(k, &["HASKAP_", "LD_", "PYTHONPATH", "PYTHONHOME"])
        };
        let strange = sorted(self.env.keys().filter(refused));
        if !strange.is_empty() {
            bad!("stack step {name}'s env may not set {}", list(strange));
        }
        let env = self.env.iter().map(|(k, v)| (k.to_string(), v));
        let argv = self.argv.iter().enumerate();
        for (k, v) in env.chain(argv.map(|(i, a)| (format!("argv[{i}]"), a))) {
            for host in hosts_in(v)? {
                // Every address a stack step is told of: its stack's own loopback, never anywhere else.
                if !matches!(&*host.to_lowercase(), "127.0.0.1" | "localhost" | "[::1]") {
                    bad!(
                        "stack step {name}: {k} names {host}, which is not its stack's own loopback"
                    );
                }
            }
        }
        Ok(())
    }
}

// Returns: Whether ``tools`` are names of a server's tools, each once, one at least.
fn is_tool(name: &str) -> bool {
    named(name, "A-Za-z0-9_-", "A-Za-z0-9_-", 64)
}

impl Model for StackMcp {
    fn check(&self) -> Sound {
        if !named(&self.name, "a-z", "a-z0-9_-", 32) {
            bad!("stack.mcp.name must be a short lower-case name");
        }
        if !named(&self.path, "/", "A-Za-z0-9/_-", 64) {
            bad!("stack.mcp.path must be a plain path");
        }
        if self.token_file.is_empty() != self.token_param.is_empty() {
            bad!("stack.mcp names its token's file and its parameter together");
        }
        if !self.token_param.is_empty() && !named(&self.token_param, "A-Za-z", "A-Za-z0-9_", 32) {
            bad!("stack.mcp.token_param must be a plain name");
        }
        if !self.token_file.is_empty() && !named(&self.token_file, "A-Za-z0-9", "A-Za-z0-9._-", 64)
        {
            bad!("stack.mcp.token_file must be a plain file name");
        }
        if self.tools.is_empty() || twice(&self.tools) || !strs(&self.tools).all(is_tool) {
            bad!("stack.mcp names the tools its host may call, each once");
        }
        let stray: Vec<&str> = self
            .code_tools
            .keys()
            .filter(|t| !has(&self.tools, t))
            .collect();
        if !stray.is_empty() {
            bad!(
                "stack.mcp code_tools {} are not among its tools",
                list(stray)
            );
        }
        Ok(())
    }
}

fn has(all: &List<Str>, one: &str) -> bool {
    strs(all).any(|x| x == one)
}

impl Model for ServiceStack {
    fn check(&self) -> Sound {
        let refs: Vec<&str> = self.images.iter().map(|i| &*i.r#ref).collect();
        if refs.is_empty() || twice(&refs) {
            bad!("sandbox.stack.images names each pinned image once");
        }
        let all = || self.steps.iter().chain(&self.end);
        if self.steps.is_empty() || twice(all().map(|s| &s.name)) {
            bad!("sandbox.stack names its steps, each once");
        }
        for s in all() {
            if !refs.contains(&&*s.image) {
                bad!(
                    "stack step {}'s image {} is not one of sandbox.stack.images",
                    s.name,
                    s.image
                );
            }
        }
        if let Some(s) = self.end.iter().find(|s| !s.job) {
            bad!("stack end step {} must be a job", s.name);
        }
        if self.steps.iter().any(|s| !s.outputs.is_empty()) {
            bad!("only a job at the stack's end is given the outputs folder");
        }
        let ports = self.steps.iter().map(|s| s.port).filter(|p| *p != 0);
        if twice(ports.clone()) {
            bad!("two stack services listen on one port");
        }
        if let Some(mcp) = &self.mcp {
            if !ports.clone().any(|p| p == mcp.port) {
                bad!("stack.mcp.port must be a port one of its services listens on");
            }
            if !mcp.token_file.is_empty() && self.steps.iter().all(|s| s.state.is_empty()) {
                bad!("stack.mcp's token comes from a step given the state folder");
            }
        }
        Ok(())
    }
}

impl Model for Appliance {
    fn check(&self) -> Sound {
        let refs: Vec<&str> = self.images.iter().map(|i| &*i.r#ref).collect();
        if refs.is_empty() || twice(&refs) {
            bad!("sandbox.appliance.images names each pinned image once");
        }
        let more: Vec<&str> = self.optional_images.iter().map(|i| &*i.r#ref).collect();
        if twice(&more) || more.iter().any(|m| refs.contains(m)) {
            bad!(
                "sandbox.appliance.optional_images names each extra pinned image once, none already in images"
            );
        }
        Ok(())
    }
}

// Returns: ``word in value``, as Python has it. Errors: TypeError for what holds nothing.
fn holds(value: &Value, word: &str) -> PyResult<bool> {
    Ok(match value {
        Value::Text(t) => t.contains(word),
        Value::List(l) | Value::Tuple(l) => l.iter().any(|x| x.text() == Some(word)),
        Value::Map(_) => value.get(word).is_some(),
        other => {
            let what = kind(other).unwrap_or_default();
            let why = format!("argument of type '{what}' is not iterable");
            return Err(PyTypeError::new_err(why));
        }
    })
}

impl Model for Sandbox {
    // Returns: ``given`` with this platform's needs (``platform_needs``) as its ``needs``, and no engine images
    //   where the container engine is not among them; unchanged elsewhere.
    fn before(given: &Value) -> Result<Option<Value>, Bad> {
        let Some(needs) = given.get("platform_needs") else {
            return Ok(None);
        };
        if !needs.truthy()? {
            return Ok(None);
        }
        let strange = strange_platforms(needs)?;
        if !strange.is_empty() {
            bad!("sandbox.platform_needs names unknown platforms {strange}");
        }
        let here = here()?;
        if !holds(needs, &here)? {
            return Ok(None);
        }
        let Some(own) = needs.get(&here) else {
            let what = kind(needs)?;
            let why = format!("{what} indices must be integers or slices, not str");
            return Err(PyTypeError::new_err(why).into());
        };
        let own = if own.truthy()? {
            walked(own)?
        } else {
            Vec::new()
        };
        let own = Value::List(own.into());
        let made = given.with("needs", own.clone());
        Ok(Some(if holds(&own, "container-engine")? {
            made
        } else {
            made.without("engine_images")
        }))
    }

    fn check(&self) -> Sound {
        let needs = |what: &str| self.needs.iter().any(|n| &**n == what);
        let any = |all: &[&str]| all.iter().any(|n| needs(n));
        if twice(self.needs.iter().map(|n| n.word())) {
            bad!("sandbox.needs names a need twice");
        }
        if !self.shared_home.is_empty() && !self.home {
            bad!("sandbox.shared_home is of the home Haskap keeps for it: sandbox.home");
        }
        for place in strs(&self.shared_home) {
            if place == "." {
                if self.shared_home.len() > 1 {
                    bad!("sandbox.shared_home names all of the home with \".\", or folders in it");
                }
                continue;
            }
            inside(place, "a sandbox.shared_home folder")?;
            if own_parts(place).next().unwrap_or("").eq_ignore_ascii_case("by-project") {
                bad!("sandbox.shared_home {} is a folder of Haskap's own", repr(place));
            }
        }
        if twice(&self.shared_home) {
            bad!("sandbox.shared_home names a folder twice");
        }
        if needs("service-stack") != self.stack.is_some() {
            bad!(
                "an entry that needs a service stack names its sandbox.stack, and only such an entry does"
            );
        }
        if needs("container") && self.image.is_none() {
            bad!("an entry that needs a container names its pinned sandbox.image");
        }
        if self.image.is_some() && !needs("container") {
            bad!("sandbox.image is only for an entry that needs a container");
        }
        if needs("container-engine") && self.engine_images.is_empty() {
            bad!(
                "an entry that needs the container engine names its allowed sandbox.engine_images (pinned by digest)"
            );
        }
        if !self.engine_images.is_empty() && !needs("container-engine") {
            bad!("sandbox.engine_images is only for an entry that needs the container engine");
        }
        if needs("container-engine") && needs("container") {
            bad!(
                "an entry runs on a container image itself, or starts containers of its own, not both"
            );
        }
        if needs("container-daemon") && any(&["container", "container-engine"]) {
            bad!("an entry with the container daemon has no other container need");
        }
        if needs("machine-appliance") != self.appliance.is_some() {
            bad!(
                "an entry that needs a machine appliance names its sandbox.appliance, and only such an entry does"
            );
        }
        let others = [
            "container",
            "container-engine",
            "container-daemon",
            "service-stack",
        ];
        if needs("machine-appliance") && any(&others) {
            bad!(
                "an entry that runs an appliance on a machine's own Docker has no other container need"
            );
        }
        if !self.browser.is_empty() {
            if !needs("browser") {
                bad!(
                    "only an entry that needs a browser names a pinned sandbox.browser (a path in its installation)"
                );
            }
            inside(&self.browser, "sandbox.browser")?;
        }
        Ok(())
    }
}

pub fn compute_platforms(v: &List<Str>) -> Sound {
    let strange = unknown(strs(v));
    if !strange.is_empty() || twice(v) {
        bad!(
            "compute.platforms must name platforms once each from {} (unknown: {})",
            platforms(),
            list(strange)
        );
    }
    Ok(())
}

impl Model for Compute {}

// ------------------------------------------------------------------ what it says of itself

impl Model for SupportException {
    fn check(&self) -> Sound {
        if !CONNECTIONS.contains(&&*self.connection) {
            bad!(
                "exception names connection {}, not one of {}",
                repr(&self.connection),
                CONNECTIONS.join(", ")
            );
        }
        if self.compute.is_empty() || twice(self.compute.iter().map(|c| c.word())) {
            bad!("an exception names its compute (local, machine), each once");
        }
        if words(&self.reason).count() < 4 {
            bad!("an exception gives its reason in plain words");
        }
        Ok(())
    }
}

impl Model for ModifierException {
    fn check(&self) -> Sound {
        if !self.connection.is_empty() && !CONNECTIONS.contains(&&*self.connection) {
            bad!(
                "modifier exception names connection {}",
                repr(&self.connection)
            );
        }
        if words(&self.reason).count() < 4 {
            bad!("a modifier exception gives its reason in plain words");
        }
        let known = Python::attach(|py| {
            from(py, "harness.host.modifiers", "KINDS")?.contains(&*self.modifier)
        })?;
        if !known {
            bad!("there is no modifier {}", repr(&self.modifier));
        }
        Ok(())
    }
}

impl Model for ModifierSupport {
    fn check(&self) -> Sound {
        if twice(self.exceptions.iter().map(|x| (&x.modifier, &x.connection))) {
            bad!("modifiers.exceptions names a modifier and connection twice");
        }
        Ok(())
    }
}

impl Model for Limits {}
impl Model for Risk {}
impl Model for AccountUse {}
impl Model for OptionalTools {}
impl Model for Tests {}

impl Model for Usage {
    fn check(&self) -> Sound {
        if self.requests.0 < 0 || self.requests.1 < self.requests.0 {
            bad!("usage requests must be [fewest, most], not negative");
        }
        let minutes = self.minutes.as_ref();
        if minutes.is_some_and(|m| m.0 < 0.0 || m.1 < m.0) {
            bad!("usage minutes must be [fewest, most], not negative");
        }
        if !self.model.contains('/') {
            bad!("usage model must be route/model");
        }
        Ok(())
    }
}

// Returns: Whether ``id`` is an entry's id.
fn is_id(id: &str) -> bool {
    let id = line(id);
    id.len() > 1 && named(id, "a-z0-9", "a-z0-9-", 63)
}

pub fn instead_entry(v: &Str) -> Sound {
    if !is_id(v) {
        bad!("choose.instead names a catalog entry by its id");
    }
    Ok(())
}

impl Model for Instead {}

impl Model for Choose {
    fn check(&self) -> Sound {
        let needs = overlaps::needs().unwrap_or_default();
        let strange = strs(&self.needs).filter(|n| !needs.contains_key(*n));
        let strange: Vec<&str> = strange.collect();
        if !strange.is_empty() || twice(&self.needs) {
            let known: Vec<&str> = needs.keys().map(String::as_str).collect();
            bad!(
                "choose.for names known needs once each (unknown: {}; known: {})",
                list(strange),
                known.join(", ")
            );
        }
        if twice(self.instead.iter().map(|x| &x.entry)) {
            bad!("choose.instead names an entry once");
        }
        if strs(&self.takes).any(|t| !(10..=200).contains(&t.chars().count())) {
            bad!("choose.takes says each thing in 10 to 200 characters");
        }
        for s in &self.sources {
            inside(s, "choose.sources")?;
        }
        Ok(())
    }
}

// The variables the cache sets in its run, which no pack.env may set itself.
pub const CACHE_ENV: [&str; 2] = ["HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"];
// The hosts a cache of each kind is filled from: an entry that keeps one reaches at least one.
pub const CACHE_SOURCES: [(&str, &str); 1] = [("huggingface-hub", "huggingface.co")];

pub fn cache_repo(v: &Str) -> Sound {
    // A Hugging Face repository id: <owner>/<name>.
    let part = |p: &str| named(p, "A-Za-z0-9", "A-Za-z0-9._-", 96);
    let sound = line(v)
        .split_once('/')
        .is_some_and(|(o, n)| part(o) && part(n));
    if !sound || v.contains("..") {
        bad!(
            "cache.revisions repo {} is not a Hugging Face repository id (owner/name)",
            repr(v)
        );
    }
    Ok(())
}

pub fn cache_revision(v: &Str) -> Sound {
    if !hex(line(v), 40) {
        bad!(
            "cache.revisions revision {} is not an immutable commit (40 lower-case hex characters)",
            repr(v)
        );
    }
    Ok(())
}

impl Model for CacheRevision {}

impl Model for Cache {
    fn check(&self) -> Sound {
        if !says(&self.what) {
            bad!("cache.what says in words what it keeps");
        }
        if self.revisions.is_empty() {
            bad!("cache.revisions names the pinned revisions it keeps");
        }
        if twice(
            self.revisions
                .iter()
                .map(|r| (r.kind.word(), r.repo.to_lowercase())),
        ) {
            bad!("cache.revisions names each repository once");
        }
        Ok(())
    }
}

// ------------------------------------------------------------------ what a skill pack gives its hosts

// The licence names of a program that may not be copied, only run as published.
pub const PROPRIETARY: [&str; 2] = ["proprietary", "LicenseRef-proprietary"];
// The host agents a skill pack may run on: catalog entries that discover Agent Skills (SKILL.md folders) and
// are given a pack's skills by their adapters (harness.entries.packs).
pub const PACK_HOSTS: [&str; 3] = ["claude-code", "codex", "opencode"];
// The host agents an orchestrator may start (its manifest's ``agents``: adapters/_shared/host_agents.py wraps
// each in its own adapter's controls): the pack hosts, pi and goose (goose in a jail of its own, its commands
// checked at exec there).
pub const ORCHESTRATOR_AGENTS: [&str; 11] = [
    "claude-code",
    "codex",
    "opencode",
    "pi",
    "goose",
    "gemini-cli",
    "qwen-code",
    "aider",
    "copilot-cli",
    "kimi-cli",
    "roo-cli",
];

pub fn skill_name(v: &Str) -> Sound {
    if !named(v, "a-z0-9", "a-z0-9-", 64) {
        bad!(
            "skill name {} must be lower-case letters, digits and dashes",
            repr(v)
        );
    }
    Ok(())
}

pub fn skill_platforms(v: &List<Str>) -> Sound {
    if twice(v) || !strs(v).all(known) {
        let all = list(strs(v));
        let all = &all[1..all.len() - 1];
        // (As Python writes a tuple.)
        let comma = if v.len() == 1 { "," } else { "" };
        bad!(
            "a skill's platforms must name platforms once each from {}: ({all}{comma})",
            platforms()
        );
    }
    Ok(())
}

pub fn skill_path(v: &Str) -> Sound {
    if v.is_empty() || escapes(v) {
        bad!(
            "a skill's path must be a folder inside the pack's source: {}",
            repr(v)
        );
    }
    Ok(())
}

impl Model for PackSkill {}

pub fn not_free(v: &Str) -> Sound {
    if areas::is_free(v) {
        bad!("a non-free part's licence is not free; {v} is (its source is the entry's own)");
    }
    Ok(())
}

impl Model for NonFreePart {}

impl Model for PackRemoteMcp {
    fn check(&self) -> Sound {
        if self.url.is_empty() == self.url_env.is_empty() {
            bad!("a remote MCP server names its url or its account's url_env, one of them");
        }
        if !self.url.is_empty() && !self.url.starts_with("https://") {
            bad!("a remote MCP server's url is https://");
        }
        for v in [&self.url_env, &self.token_env, &self.basic_user_env] {
            if !v.is_empty() && !is_variable(line(v)) {
                bad!("{} is not a variable name", repr(v));
            }
        }
        if !named(&self.header, "A-Za-z", "A-Za-z0-9-", 64) {
            bad!("a remote MCP server's header is a header name");
        }
        if !self.scheme.is_empty() && !named(&self.scheme, "A-Za-z", "A-Za-z", 32) {
            bad!("a remote MCP server's scheme is one word (Bearer)");
        }
        if self.token_optional && self.url.is_empty() {
            bad!("a remote MCP server given without its account names its url");
        }
        if !self.basic_user_env.is_empty()
            && !(self.scheme.eq_ignore_ascii_case("basic")
                && self.header.eq_ignore_ascii_case("authorization"))
        {
            bad!("a remote MCP server with basic_user_env sends Authorization: Basic");
        }
        Ok(())
    }
}

impl Model for PackMcpAccount {}

impl Model for PackMcp {
    fn check(&self) -> Sound {
        inside(&self.command, "pack.mcp command")?;
        for (plat, command) in self.platform_commands.iter() {
            if !known(plat) {
                bad!(
                    "pack.mcp platform_commands names {}, not a platform",
                    repr(plat)
                );
            }
            inside(command, &format!("pack.mcp platform_commands {plat}"))?;
        }
        if self.tools.is_empty() || twice(&self.tools) {
            bad!("pack.mcp names the tools its host may call, each once");
        }
        let more: Vec<&str> = self
            .by_account
            .values()
            .flat_map(|a| strs(&a.tools))
            .collect();
        let all = strs(&self.tools)
            .chain(self.code_tools.keys())
            .chain(more.iter().copied());
        let strange: Vec<&str> = all.filter(|t| !is_tool(t)).collect();
        if !strange.is_empty() {
            bad!("pack.mcp tools {} are not tool names", list(strange));
        }
        let stray: Vec<&str> = self
            .code_tools
            .keys()
            .filter(|t| !has(&self.tools, t))
            .collect();
        if !stray.is_empty() {
            bad!(
                "pack.mcp code_tools {} are not among its tools",
                list(stray)
            );
        }
        if !self.code_files.is_empty()
            && (&*self.code_language != "javascript"
                || !self.code_files.keys().all(|f| self.code_tools.has(f)))
        {
            bad!("pack.mcp code_files are JavaScript code_tools' own");
        }
        let stray: Vec<&str> = self.ops.keys().filter(|t| !has(&self.tools, t)).collect();
        if !stray.is_empty() {
            bad!("pack.mcp ops {} are not among its tools", list(stray));
        }
        let sound = |ops: &List<Str>| !ops.is_empty() && !twice(ops) && strs(ops).all(is_tool);
        if !self.ops.values().all(sound) {
            bad!("pack.mcp ops names each tool's ops, each once");
        }
        if twice(&more) || more.iter().any(|t| has(&self.tools, t)) {
            bad!("pack.mcp by_account names tools beside its tools, each once");
        }
        let unset = self.by_account.values().flat_map(|a| strs(&a.unset));
        let unset: Vec<&str> = unset.filter(|v| !self.env.has(v)).collect();
        if !unset.is_empty() {
            bad!(
                "pack.mcp by_account unsets {}, which its env does not set",
                list(unset)
            );
        }
        Ok(())
    }
}

// What a pack's env may never set: Haskap's own, where programs and libraries are found, a way out, a key, a
// token, a model's address.
const PACK_ENV_REFUSED: [&str; 12] = [
    "PATH",
    "HOME",
    "TMPDIR",
    "SHELL",
    "USER",
    "LOGNAME",
    "PWD",
    "BASH_ENV",
    "ENV",
    "DISPLAY",
    "XAUTHORITY",
    "NODE_OPTIONS",
];
const PACK_ENV_REFUSED_STARTS: [&str; 11] = [
    "HASKAP_",
    "LD_",
    "PYTHON",
    "CLAUDE",
    "CODEX",
    "ANTHROPIC",
    "OPENAI",
    "XDG_",
    "GIT_",
    "SSL_",
    "NO_PROXY",
];
const PACK_ENV_REFUSED_ENDS: [&str; 8] = [
    "_PROXY",
    "_KEY",
    "_TOKEN",
    "_SECRET",
    "_BASE_URL",
    "_URL",
    "_HOST",
    "_PATH",
];
// Whose commits a pack's git makes, where it pushes them with the person's account: the person's
// (harness.github.person), which the broker puts in place of these, for git's own variables alone.
pub const PACK_PERSON: [(&str, &str); 4] = [
    ("GIT_AUTHOR_NAME", "{person:name}"),
    ("GIT_AUTHOR_EMAIL", "{person:email}"),
    ("GIT_COMMITTER_NAME", "{person:name}"),
    ("GIT_COMMITTER_EMAIL", "{person:email}"),
];
// The one kind of path a pack's env may set: where a tool finds what the pack pinned in its own read-only
// installation (its value "{install}/..."), never a folder elsewhere and never a search path for programs or
// libraries: Playwright's browsers folder (the pinned browser build it starts, unpacked there); Godot's Android
// export's debug keystore (the one the Android SDK entry makes when it is installed); EasyOCR's models folder
// (the pinned detector and recognition models it loads instead of downloading them); the pinned Chrome and
// ChromeDriver that @axe-core/cli (CHROME_TEST_PATH, CHROMEDRIVER_TEST_PATH) and Puppeteer
// (PUPPETEER_EXECUTABLE_PATH) start instead of downloading their own; gstack's browser's Chrome
// (GSTACK_CHROMIUM_PATH: its wrapper of the pinned Chrome builds); Docling's models folder; the pinned
// LibreOffice Marp starts; the pinned browser Kaleido draws Plotly's pictures in (BROWSER_PATH);
// GraphicsMagick's own settings folder, for GNU Octave's pictures.
const PACK_ENV_INSTALL_PATHS: [&str; 11] = [
    "PLAYWRIGHT_BROWSERS_PATH",
    "GODOT_ANDROID_KEYSTORE_DEBUG_PATH",
    "EASYOCR_MODULE_PATH",
    "CHROME_TEST_PATH",
    "CHROMEDRIVER_TEST_PATH",
    "PUPPETEER_EXECUTABLE_PATH",
    "GSTACK_CHROMIUM_PATH",
    "DOCLING_ARTIFACTS_PATH",
    "SOFFICE_PATH",
    "BROWSER_PATH",
    "MAGICK_CONFIGURE_PATH",
];

// Returns: Whether ``name`` is a variable a pack may set, by its name and start alone.
fn is_free_variable(name: &str) -> bool {
    is_variable(name)
        && !PACK_ENV_REFUSED.contains(&name)
        && !starts(name, &PACK_ENV_REFUSED_STARTS)
}

impl Model for PackContainerTool {
    fn check(&self) -> Sound {
        if self.argv.first().is_none_or(|a| !a.starts_with('/')) {
            bad!("pack.container_tools argv starts with the program's absolute path in its image");
        }
        for (place, rel) in self.mounts.iter() {
            let own = place.starts_with('/') && normal(place) == place;
            if !own
                || matches!(
                    place.split('/').nth(1),
                    Some("" | "proc" | "dev" | "tmp" | "run" | "usr" | "etc")
                        | Some("bin" | "sbin" | "lib" | "lib64")
                )
            {
                bad!(
                    "pack.container_tools mount {} must be a folder of its own in the container, not a system place",
                    repr(place)
                );
            }
            inside(rel, "a pack.container_tools mount")?;
        }
        let refused = |k: &&str| !is_free_variable(k) || ends(k, &PACK_ENV_REFUSED_ENDS);
        let strange = sorted(self.env.keys().filter(refused));
        if !strange.is_empty() {
            bad!("pack.container_tools env may not set {}", list(strange));
        }
        Ok(())
    }
}

// Returns: Whether ``name`` is a plain folder's name.
fn is_folder(name: &str) -> bool {
    named(name, "a-z0-9", "a-z0-9_-", 64)
}

impl Model for PackCheckout {
    fn check(&self) -> Sound {
        for place in self.data.keys() {
            inside(place, "a pack.checkout data folder")?;
        }
        if !is_folder(&self.name) {
            bad!("pack.checkout.name must be a plain folder name");
        }
        for name in std::iter::once(&self.env).chain(&self.env_also) {
            if !is_free_variable(name) {
                bad!("pack.checkout.env may not be {}", repr(name));
            }
        }
        inside(&self.source, "pack.checkout source")?;
        for (place, what) in self.links.iter() {
            inside(place, "a pack.checkout link")?;
            inside(what, "a pack.checkout link's folder")?;
        }
        let hub = (!self.hub.is_empty()).then_some(&self.hub);
        for place in self.path.iter().chain(hub) {
            inside(place, "a pack.checkout folder")?;
        }
        Ok(())
    }
}

impl Model for PackWorkdir {
    fn check(&self) -> Sound {
        if !is_folder(&self.name) {
            bad!("pack.workdir.name must be a plain folder name");
        }
        for (place, what) in self.links.iter().chain(self.files.iter()) {
            inside(place, "a pack.workdir path")?;
            inside(what, "a pack.workdir source")?;
        }
        Ok(())
    }
}

impl Model for PackPlugin {
    fn check(&self) -> Sound {
        let agents = !self.agents.is_empty() || !self.more_agents.is_empty();
        let (hooks, commands) = (!self.hooks.is_empty(), !self.commands.is_empty());
        if !agents && !hooks && !commands {
            bad!("pack.plugin names its agents, commands or hooks folder");
        }
        if self.everywhere && !(agents || commands) {
            bad!("pack.plugin everywhere gives its agents and commands: name a folder");
        }
        if !self.more_hooks.is_empty() && !hooks {
            bad!("pack.plugin more_hooks are scripts of its hooks folder (hooks)");
        }
        let scripts = self.more_hooks.values().flat_map(strs);
        let own = [&*self.agents, &*self.commands, &*self.hooks];
        let more = strs(&self.folders).chain(strs(&self.more_agents));
        for p in own.into_iter().chain(more).chain(scripts) {
            if !p.is_empty() {
                inside(p, "a pack.plugin folder")?;
            }
        }
        if !self.agent_tools.is_empty() && !agents {
            bad!("pack.plugin agent_tools are its agents' words: name its agents");
        }
        let names: Vec<&str> = strs(&self.folders).map(name).collect();
        let read = ["agents", "hooks", "skills", "commands", ".claude-plugin"];
        if twice(&names) || names.iter().any(|n| read.contains(n)) {
            bad!(
                "pack.plugin folders are found by their names, each once, never one Claude Code reads a plugin's parts from"
            );
        }
        if !self.folders.is_empty() && !hooks {
            bad!("pack.plugin folders are what its hooks run: name its hooks");
        }
        if !self.hooks_settings.is_empty() && !hooks {
            bad!("pack.plugin hooks_settings needs its hooks folder (hooks)");
        }
        Ok(())
    }
}

impl Model for PackOwnProgram {
    fn check(&self) -> Sound {
        if !is_free_variable(&self.field) {
            bad!(
                "pack.own_programs {}: {} is not a variable a pack may set",
                self.name,
                repr(&self.field)
            );
        }
        if self.marks.is_empty() {
            bad!(
                "pack.own_programs {} names the file that shows the folder holds it (marks)",
                self.name
            );
        }
        let what = format!("pack.own_programs {}", self.name);
        for rel in self.marks.iter().chain(&self.bin).chain(&self.writes) {
            inside(rel, &what)?;
        }
        Ok(())
    }
}

impl Model for PackAccount {
    fn check(&self) -> Sound {
        let strange: Vec<&str> = self.env.keys().filter(|k| !is_free_variable(k)).collect();
        if !strange.is_empty() || (self.env.is_empty() && self.home.is_empty()) {
            bad!(
                "pack.account env must name its tools' own settings: {}",
                list(strange)
            );
        }
        if !self.env.is_empty()
            && self.home.is_empty()
            && !self.env.values().any(|v| v.contains("{account}"))
        {
            bad!("pack.account env points its tools at the account folder");
        }
        let strange = sorted(unknown(self.platform_home.keys()));
        if !strange.is_empty() {
            bad!(
                "pack.account platform_home names no platform: {}",
                list(strange)
            );
        }
        for h in strs(&self.home).chain(self.platform_home.values().flat_map(strs)) {
            if h.is_empty()
                || escapes(h)
                || matches!(h, "." | "./")
                || matches!(
                    first(h)?,
                    ".ssh" | ".gnupg" | ".haskap" | ".claude" | ".codex"
                )
            {
                bad!(
                    "pack.account home names a vendor's own folder under a home: {}",
                    repr(h)
                );
            }
        }
        let named = |rel: &str| {
            let there = self.platform_home.values().flat_map(strs);
            strs(&self.home).chain(there).any(|h| h == rel)
        };
        for (rel, own) in self.programs.iter() {
            if !named(rel) {
                bad!(
                    "pack.account programs names a folder that is not in its home: {}",
                    repr(rel)
                );
            }
            for each in own {
                inside(each, "pack.account programs")?;
            }
        }
        if !says(&self.signin) {
            bad!("pack.account signin is the vendor's own sign-in command");
        }
        if self.required && !self.adds.is_empty() {
            bad!("pack.account adds says what an optional account adds");
        }
        for f in std::iter::once(&self.state_file).chain(&self.state_also) {
            if f.is_empty() || escapes(f) {
                bad!("pack.account state_file is a file in the account folder");
            }
        }
        Ok(())
    }
}

pub fn pack_controls(v: &Map<Str>) -> Sound {
    if v.is_empty() { Ok(()) } else { controls(v) }
}

pub fn accounts_env(v: &Str) -> Sound {
    if !v.is_empty() && (escapes(v) || v.ends_with('/')) {
        bad!("pack.accounts_env is a file under its host's home");
    }
    Ok(())
}

// Returns: Whether ``name`` is a command a pack's tool is called by on its host's PATH ("godot", "blender",
//   "clang++", and a vendor's own capitalised name its instructions use: "UnrealEditor-Cmd").
fn is_command(name: &str) -> bool {
    named(line(name), "A-Za-z0-9", "A-Za-z0-9._+-", 64)
}

impl Model for Pack {
    fn check(&self) -> Sound {
        let stray = self.companion_uses.keys();
        let stray: Vec<&str> = stray.filter(|c| !has(&self.companions, c)).collect();
        if !stray.is_empty() {
            bad!(
                "pack.companion_uses names entries not among its companions: {}",
                list(stray)
            );
        }
        if self.hosts.is_empty() || twice(&self.hosts) {
            bad!("pack.hosts must name its host entries, each once");
        }
        let claude = has(&self.hosts, "claude-code");
        if self.plugin.is_some() && !claude {
            bad!(
                "pack.plugin is a Claude Code plugin's agents and hooks: its hosts include claude-code"
            );
        }
        if !self.plugins.is_empty() {
            if !claude {
                bad!("pack.plugins are Claude Code plugins: its hosts include claude-code");
            }
            if self.plugin.is_some() {
                bad!(
                    "a pack names its plugin (pack.plugin) or its plugins (pack.plugins), not both"
                );
            }
            for p in &self.plugins {
                // ("." for a source that is one plugin itself.)
                if &**p != "." {
                    inside(p, "a pack.plugins folder")?;
                }
            }
            if twice(&self.plugins) {
                bad!("pack.plugins names a folder twice");
            }
        }
        for files in self.hooks_when.values() {
            if files.is_empty() {
                bad!("pack.hooks_when names no file");
            }
            for f in files {
                inside(f, "a pack.hooks_when file")?;
            }
        }
        let strange: Vec<&str> = strs(&self.hosts)
            .filter(|h| !PACK_HOSTS.contains(h))
            .collect();
        if !strange.is_empty() {
            bad!(
                "pack.hosts {} are not host agents a pack runs on ({})",
                list(strange),
                PACK_HOSTS.join(", ")
            );
        }
        if twice(self.skills.iter().map(|s| &s.name)) {
            bad!("pack.skills must name its skills each once");
        }
        let sources = self.skills.iter().map(|s| &*s.source);
        let stray = sorted(sources.filter(|s| !s.is_empty() && !has(&self.companions, s)));
        if !stray.is_empty() {
            bad!(
                "pack.skills' sources {} are not among its companions",
                list(stray)
            );
        }
        if self.skills.is_empty()
            && self.tools.is_empty()
            && self.brief.is_empty()
            && self.mcp.is_empty()
            && self.python.is_empty()
        {
            bad!(
                "pack.skills must name at least one skill (or the pack gives its host tools and a brief)"
            );
        }
        let odd = |n: &&str| !named(n, "a-z0-9", "a-z0-9-", 32);
        let odd: Vec<&str> = self.mcp.keys().filter(odd).collect();
        if !odd.is_empty() {
            bad!("pack.mcp names {} are not server names", list(odd));
        }
        self.commands()?;
        self.folders()?;
        self.env_sound()?;
        model_tools(&self.tool_routes, &self.intercept)?;
        self.clients_sound()
    }
}

impl Pack {
    fn commands(&self) -> Sound {
        for (name, path) in self.tools.iter() {
            if !is_command(name) {
                bad!("pack.tools: {} is not a command name", repr(name));
            }
            inside(path, &format!("pack.tools {name}"))?;
        }
        for (plat, tools) in self.platform_tools.iter() {
            if !known(plat) {
                bad!(
                    "pack.platform_tools names an unknown platform {}",
                    repr(plat)
                );
            }
            for (name, path) in tools.iter() {
                if !is_command(name) || self.tools.has(name) {
                    bad!(
                        "pack.platform_tools: {} is not a command name of its own",
                        repr(name)
                    );
                }
                inside(path, &format!("pack.platform_tools {plat} {name}"))?;
            }
        }
        for (name, path) in self.adapter_tools.iter() {
            if !is_command(name) || self.tools.has(name) {
                bad!(
                    "pack.adapter_tools: {} is not a command name of its own",
                    repr(name)
                );
            }
            inside(path, &format!("pack.adapter_tools {name}"))?;
        }
        for (plat, tools) in self.platform_adapter_tools.iter() {
            if !known(plat) {
                bad!(
                    "pack.platform_adapter_tools names an unknown platform {}",
                    repr(plat)
                );
            }
            for (name, path) in tools.iter() {
                if !is_command(name)
                    || self.tools.has(name)
                    || self.adapter_tools.has(name)
                    || self.platform_tools.get(plat).is_some_and(|t| t.has(name))
                {
                    bad!(
                        "pack.platform_adapter_tools: {} is not a command name of its own",
                        repr(name)
                    );
                }
                inside(path, &format!("pack.platform_adapter_tools {plat} {name}"))?;
            }
        }
        for name in self.container_tools.keys() {
            if !is_command(name) || self.tools.has(name) {
                bad!(
                    "pack.container_tools: {} is not a command name of its own",
                    repr(name)
                );
            }
        }
        Ok(())
    }

    fn folders(&self) -> Sound {
        if !self.brief.is_empty() {
            inside(&self.brief, "pack.brief")?;
        }
        for (place, what) in self.home_links.iter() {
            inside(place, "a pack.home_links place")?;
            inside(what, "a pack.home_links folder")?;
            let top = own_parts(place).next().unwrap_or("");
            if matches!(top, ".ssh" | ".gnupg" | ".haskap" | ".config" | ".local")
                || own_parts(place).count() < 2
            {
                bad!(
                    "pack.home_links {} is a folder of its own under a home, never a home's own settings or keys",
                    repr(place)
                );
            }
            if self.tools.is_empty() && self.platform_tools.is_empty() {
                bad!(
                    "pack.home_links are folders of its installation, which its host reads with its tools: name them"
                );
            }
        }
        for place in strs(&self.keeps) {
            inside(place, "a pack.keeps folder")?;
            let top = own_parts(place).next().unwrap_or("");
            // (A hidden folder at a home's top is another program's settings: name one in it.)
            if (own_parts(place).count() < 2 && top.starts_with('.'))
                || matches!(top, ".ssh" | ".gnupg" | ".haskap")
            {
                bad!(
                    "pack.keeps {} is a folder of its own under a home, never a home's own settings or keys",
                    repr(place)
                );
            }
        }
        if twice(&self.keeps) {
            bad!("pack.keeps names a folder twice");
        }
        if !self.python.is_empty() {
            inside(&self.python, "pack.python")?;
        }
        for path in &self.libraries {
            inside(path, "pack.libraries")?;
        }
        if twice(&self.libraries) {
            bad!("pack.libraries names a folder twice");
        }
        Ok(())
    }

    fn env_sound(&self) -> Sound {
        let stray = sorted(unknown(self.platform_env.keys()));
        if !stray.is_empty() {
            bad!(
                "pack.platform_env names platforms Haskap has not: {}",
                list(stray)
            );
        }
        let refused = |(k, v): &(&str, &Str)| {
            let person = PACK_PERSON.iter().any(|(n, p)| n == k && *p == &***v);
            let own = PACK_ENV_INSTALL_PATHS.contains(k) && v.starts_with("{install}/");
            !person
                && (!is_free_variable(k)
                    || v.contains("{person:")
                    || (ends(k, &PACK_ENV_REFUSED_ENDS) && !own))
        };
        let more = self.platform_env.values().flat_map(|e| e.iter());
        let mut strange: Vec<&str> = self
            .env
            .iter()
            .chain(more)
            .filter(refused)
            .map(|(k, _)| k)
            .collect();
        if !strange.is_empty() {
            strange.sort_unstable();
            bad!(
                "pack.env may not set {}: only its tools' own settings, never Haskap's, a path, a proxy, a key or a token",
                list(strange)
            );
        }
        Ok(())
    }

    fn clients_sound(&self) -> Sound {
        if twice(self.clients.iter().map(|c| c.word())) {
            bad!("pack.clients names a client twice");
        }
        let without = |client: &str, provider: &str| {
            self.clients.iter().any(|c| &**c == client)
                && !self.tool_routes.iter().any(|r| &*r.provider == provider)
        };
        if without("claude-code", "anthropic") {
            bad!(
                "pack.clients claude-code reaches Anthropic's models on the pack's anthropic tool route: name one"
            );
        }
        if without("gemini-cli", "gemini") {
            bad!(
                "pack.clients gemini-cli reaches Gemini's models on the pack's gemini tool route: name one"
            );
        }
        if without("antigravity", "antigravity") {
            bad!(
                "pack.clients antigravity is answered on the pack's antigravity tool route: name one"
            );
        }
        if without("codex", "openai") {
            bad!(
                "pack.clients codex reaches OpenAI's models on the pack's openai tool route: name one"
            );
        }
        Ok(())
    }

    // Returns: The highest risk tier of the skills it offers; a pack whose host runs its tools is R1 at least
    //   (each command checked first), as is one whose plugin hooks run its programs.
    pub fn tier(&self) -> &'static str {
        let runs = !self.tools.is_empty()
            || !self.mcp.is_empty()
            || !self.adapter_tools.is_empty()
            || !self.platform_adapter_tools.is_empty()
            || !self.platform_tools.is_empty()
            || !self.python.is_empty()
            || !self.container_tools.is_empty()
            || self.plugin.as_ref().is_some_and(|p| !p.hooks.is_empty())
            || !self.plugins.is_empty();
        let own = if runs { "R1" } else { "R0" };
        let skills = self.skills.iter().map(|s| s.risk.word());
        skills.fold(own, |a, b| a.max(b))
    }
}

// ------------------------------------------------------------------ the entry

// Checks that ``v`` delivers every control (DELIVERY), each by a mechanism it has: an entry's controls, or its
//   agent mode's (pack.controls).
pub fn controls(v: &Map<Str>) -> Sound {
    if v.has("search_cap") {
        bad!(
            "controls.search_cap is now controls.search (blocked or recorded): web search has no search limit, and each search is recorded"
        );
    }
    let by = |c: &str| DELIVERY.iter().find(|(name, _)| *name == c);
    let missing: Vec<&str> = DELIVERY
        .iter()
        .map(|(c, _)| *c)
        .filter(|c| !v.has(c))
        .collect();
    if !missing.is_empty() {
        bad!(
            "every control must be delivered; missing: {}",
            missing.join(", ")
        );
    }
    let strange: Vec<&str> = v.keys().filter(|c| by(c).is_none()).collect();
    if !strange.is_empty() {
        bad!("unknown controls: {}", strange.join(", "));
    }
    let has = |(c, m): &(&str, &Str)| by(c).is_some_and(|(_, ways)| ways.contains(&&***m));
    let none: Vec<String> = v
        .iter()
        .filter(|x| !has(x))
        .map(|(c, m)| format!("{c}={m}"))
        .collect();
    if !none.is_empty() {
        bad!("no such delivery mechanism: {}", none.join(", "));
    }
    Ok(())
}

pub fn accounts(v: &List<Str>) -> Sound {
    if v.is_empty() {
        return Ok(());
    }
    let strange = missing(v, "harness.entries.accounts", "ACCOUNTS")?;
    if !strange.is_empty() || twice(v) {
        let known: Vec<String> = Python::attach(|py| {
            let all = from(py, "harness.entries.accounts", "ACCOUNTS")?;
            all.try_iter()?
                .map(|a| a?.extract())
                .collect::<PyResult<_>>()
        })?;
        bad!(
            "accounts must name known accounts once each (unknown: {}; known: {})",
            list(strange),
            known.join(", ")
        );
    }
    Ok(())
}

pub fn agents(v: &List<Str>) -> Sound {
    if twice(v) || !strs(v).all(|a| ORCHESTRATOR_AGENTS.contains(&a)) {
        bad!(
            "agents must name host agents ({}), each once",
            ORCHESTRATOR_AGENTS.join(", ")
        );
    }
    Ok(())
}

pub fn schema(v: &i64) -> Sound {
    if *v != 1 {
        bad!("manifest schema {v} is not 1");
    }
    Ok(())
}

pub fn entry_id(v: &Str) -> Sound {
    if !is_id(v) {
        bad!("id must be lower-case letters, digits and dashes");
    }
    Ok(())
}

impl EntryManifest {
    // Returns: The platforms it runs on: compute.platforms, else a release's builds, else its install.extra's,
    //   else every platform but Windows. (Windows is never assumed: an entry runs there only when it says so (a
    //   release pinned for Windows, its install.extra or compute.platforms naming it), as its tools, wheels and
    //   packages must exist for Windows and its adapter must have been run there.)
    pub fn platforms(&self) -> Vec<&str> {
        if !self.compute.platforms.is_empty() {
            return strs(&self.compute.platforms).collect();
        }
        let on = self.install.release_platforms();
        let has: Box<dyn Fn(&str) -> bool> = if &*self.install.method == "release" {
            Box::new(|p| on.contains(&p))
        } else if !self.install.extra.is_empty() {
            Box::new(|p| self.install.extra.has(p))
        } else {
            Box::new(|p| !p.starts_with("windows-"))
        };
        PLATFORMS.into_iter().filter(|p| has(p)).collect()
    }

    fn has_account(&self, id: &str) -> bool {
        has(&self.accounts, id)
    }

    fn has_point(&self, id: &str) -> bool {
        self.entry_points.iter().any(|p| &*p.id == id)
    }

    fn points_sound(&self) -> Sound {
        if let Some(graph) = &self.graph {
            let stray = sorted(graph.entry_points.keys().filter(|p| !self.has_point(p)));
            if !stray.is_empty() {
                bad!(
                    "graph.entry_points names entry points it does not have: {}",
                    list(stray)
                );
            }
        }
        if let Some(shelf) = &self.shelf {
            let why: String = Python::attach(|py| {
                let group = self.group.as_deref();
                py.import("harness.entries.shelves")?
                    .call_method1("problem", (&**shelf, group))?
                    .extract()
            })?;
            if !why.is_empty() {
                bad!("{why}");
            }
        } else if self.group.is_some() {
            bad!("a group is on a shelf: name the shelf too");
        }
        let choose = self.choose.as_ref();
        if choose.is_some_and(|c| c.instead.iter().any(|x| x.entry == self.id)) {
            bad!("choose.instead names other entries, not this one");
        }
        let used = self.usage.iter().map(|u| &*u.entry_point);
        let stray = sorted(used.filter(|p| !self.has_point(p)));
        if !stray.is_empty() {
            bad!("usage names entry points it does not have: {}", list(stray));
        }
        Ok(())
    }

    // Checks that no cell is excepted twice, a narrowed connection count belongs to an entry that takes two, and
    //   compute.platforms narrows a release's builds.
    fn limits_sound(&self) -> Sound {
        let cells = self.exceptions.iter();
        if twice(cells.flat_map(|x| x.compute.iter().map(|c| (&x.connection, c.word())))) {
            bad!("exceptions name a connection and compute twice");
        }
        let most = self.models.as_ref().map_or(1, |m| m.max_connections.0);
        for p in &self.entry_points {
            if p.max_connections.is_some_and(|m| m.0 >= most) {
                bad!(
                    "entry point {}: max_connections narrows its entry's ({most}), so it is less",
                    repr(&p.id)
                );
            }
        }
        let on = self.install.release_platforms();
        let none = |p: &&str| !on.contains(p) && self.install.method_on(p) == "release";
        let extra: Vec<&str> = strs(&self.compute.platforms).filter(none).collect();
        if !extra.is_empty() {
            bad!("compute.platforms {} have no release build", list(extra));
        }
        Ok(())
    }

    fn source_sound(&self) -> Sound {
        let up = &self.upstream;
        let Some(source) = &self.source else {
            if !PROPRIETARY.contains(&&*up.licence) || &*self.install.method != "binary" {
                bad!(
                    "only a proprietary program pinned by its binary may have no source; others keep it in catalog_upstream/{}",
                    self.id
                );
            }
            if !up.commit.is_empty() || up.tag.is_empty() {
                bad!(
                    "a binary-pinned entry names its pinned version in upstream.tag and no commit"
                );
            }
            return Ok(());
        };
        // A source under a licence that is not free is kept apart, in nonfree_upstream/ (Debian's non-free
        // area): the area is the licence's, never the manifest's choice.
        let free = areas::is_free(&up.licence);
        let folder = if free {
            "catalog_upstream"
        } else {
            "nonfree_upstream"
        };
        if *source.path != format!("{folder}/{}", self.id) {
            let why = if free {
                String::new()
            } else {
                format!(" ({} is not a free licence)", areas::shown(&up.licence))
            };
            bad!("source.path must be {folder}/{}{why}", self.id);
        }
        if &*up.kind == "vendor-terms" {
            // A vendor's terms are its pin: no commit, the terms' date as its tag, and only for terms that are
            // not free.
            if !up.commit.is_empty() || !DAY.is(&up.tag)? {
                bad!(
                    "a vendor terms source has no upstream.commit and its terms' date (YYYY-MM-DD) as upstream.tag"
                );
            }
            if free {
                bad!("a vendor terms source is under the vendor's own terms, which are not free");
            }
        } else if up.commit.is_empty() {
            bad!("upstream.commit is required with a source copy");
        }
        Ok(())
    }

    // Its non-free parts belong to a free entry with a source of its own, each named as a folder and used by a
    // skill it offers; a skill's part is one of them. A skill's platforms are some of its entry's.
    fn parts_sound(&self) -> Sound {
        let skills = || self.pack.iter().flat_map(|p| p.skills.iter());
        let used = sorted(skills().map(|s| &*s.part).filter(|p| !p.is_empty()));
        let names = &self.nonfree_parts;
        if !names.is_empty() && (self.source.is_none() || !areas::is_free(&self.upstream.licence)) {
            bad!(
                "nonfree_parts are the parts of a free entry with its own source that are not free (a non-free entry is all in nonfree_upstream/)"
            );
        }
        let odd = |n: &&str| !named(n, "a-z0-9", "a-z0-9-", 63);
        let odd: Vec<&str> = names.keys().filter(odd).collect();
        if !odd.is_empty() {
            bad!("nonfree_parts names {} are not folder names", list(odd));
        }
        let none = used.iter().filter(|p| !names.has(p));
        let none: Vec<&&str> = none.collect();
        if !none.is_empty() {
            bad!("pack.skills name parts it does not have: {}", list(none));
        }
        let idle = sorted(names.keys().filter(|n| !used.contains(n)));
        if !idle.is_empty() {
            bad!("nonfree_parts {} offer no skill", list(idle));
        }
        // A skill offered on some platforms only names platforms its entry runs on, and not all.
        let on = self.platforms();
        for s in skills().filter(|s| !s.platforms.is_empty()) {
            if !strs(&s.platforms).all(|p| on.contains(&p))
                || on.iter().all(|p| has(&s.platforms, p))
            {
                bad!(
                    "pack.skills {}: its platforms {} are some of its entry's ({}), not all",
                    s.name,
                    list(strs(&s.platforms)),
                    on.join(", ")
                );
            }
        }
        Ok(())
    }

    fn search_sound(&self) -> Sound {
        let (net, by) = (&self.network, self.controls.get("search"));
        let by = by.map_or("", |b| &**b);
        let searches = &*net.search != "none" || net.hosted_search;
        if net.search_required && &*net.search != "haskap" {
            bad!("network.search_required is for an entry with search: haskap");
        }
        if searches && by != "recorded" {
            bad!(
                "an entry that searches delivers search as recorded (each search in the run's Activity)"
            );
        }
        // A skill pack's run is a run of its host, whose search (a host agent's, through Haskap:
        // adapters/_shared/web_tool.py) is the run's: a pack that needs none itself delivers its host's search
        // control.
        if !searches && by != "blocked" && !(&*self.kind == "skill-pack" && by == "recorded") {
            bad!("an entry without search delivers search as blocked");
        }
        let mode = self.pack.as_ref().and_then(|p| p.controls.get("search"));
        if !searches && mode.is_some_and(|m| !matches!(&**m, "blocked" | "recorded")) {
            bad!(
                "an agent mode without search of its own delivers its hosts' search control (pack.controls search)"
            );
        }
        Ok(())
    }

    // Returns: {the variable of each field of account ``id``: whether it is a secret one}.
    fn fields_of(id: &str) -> PyResult<Vec<(String, bool)>> {
        Python::attach(|py| {
            let all = from(py, "harness.entries.accounts", "ACCOUNTS")?;
            let account = all.call_method1("get", (id,))?;
            if account.is_none() {
                return Ok(Vec::new());
            }
            let mut out = Vec::new();
            for f in account.getattr("fields")?.try_iter()? {
                let f = f?;
                out.push((
                    f.getattr("env")?.extract()?,
                    f.getattr("secret")?.is_truthy()?,
                ));
            }
            Ok(out)
        })
    }

    fn accounts_sound(&self) -> Sound {
        if let Some(pack) = &self.pack {
            if !pack.accounts_env.is_empty() && self.accounts.is_empty() {
                bad!(
                    "pack.accounts_env holds the keys of the accounts it declares (accounts), and it declares none"
                );
            }
            for (name, r) in pack.remote_mcp.iter() {
                let account = repr(&r.account);
                if !self.has_account(&r.account) {
                    bad!("pack.remote_mcp {name}'s account {account} is not among its accounts");
                }
                let fields = Self::fields_of(&r.account)?;
                let field = |n: &Str| fields.iter().rfind(|(env, _)| *env == **n);
                let none = |n: &Str| !n.is_empty() && field(n).is_none();
                if field(&r.token_env).is_none() || none(&r.url_env) || none(&r.basic_user_env) {
                    bad!(
                        "pack.remote_mcp {name} names a field its account {account} does not have"
                    );
                }
                if field(&r.url_env).is_some_and(|(_, secret)| *secret) && !r.url_env.is_empty() {
                    bad!(
                        "pack.remote_mcp {name}'s address is a plain field of its account, never a secret one"
                    );
                }
            }
            for prog in &pack.own_programs {
                let fields = Self::fields_of(&prog.account)?;
                let field = fields.iter().rfind(|(env, _)| **env == *prog.field);
                if !self.has_account(&prog.account) || field.is_none_or(|(_, secret)| *secret) {
                    bad!(
                        "pack.own_programs {}'s folder is a plain field of one of its accounts",
                        prog.name
                    );
                }
            }
            let mut stray = Vec::new();
            for (name, s) in pack.mcp.iter() {
                let own = (!s.account.is_empty()).then_some(&*s.account);
                for a in s.by_account.keys().chain(own) {
                    if !self.has_account(a) {
                        stray.push(format!("{name}: {a}"));
                    }
                }
            }
            if !stray.is_empty() {
                bad!(
                    "pack.mcp by_account names accounts it does not declare: {}",
                    list(stray)
                );
            }
            if !pack.keeps.is_empty() && !self.sandbox.home {
                bad!("pack.keeps are held in the home Haskap keeps for it: sandbox.home");
            }
        }
        let stray = self.account_use.keys().filter(|a| !self.has_account(a));
        let stray: Vec<&str> = stray.collect();
        if !stray.is_empty() {
            bad!(
                "account_use names accounts it does not declare: {}",
                list(stray)
            );
        }
        Ok(())
    }

    fn network_sound(&self) -> Sound {
        let net = &self.network;
        let stray: Vec<&str> = strs(&net.http_hosts)
            .filter(|h| !has(&net.hosts, h))
            .collect();
        if !stray.is_empty() {
            bad!("network.http_hosts are among its hosts: {}", list(stray));
        }
        let stray = net.on_request.keys();
        let stray: Vec<&str> = stray
            .filter(|a| !a.is_empty() && !self.has_account(a))
            .collect();
        if !stray.is_empty() || (!net.on_request.is_empty() && !net.input_hosts) {
            bad!(
                "network.on_request is given with input_hosts, each account it names one it declares: {}",
                list(stray)
            );
        }
        let stray = net.inbound.iter().flat_map(|i| strs(&i.entry_points));
        let stray: Vec<&str> = stray.filter(|p| !self.has_point(p)).collect();
        if !stray.is_empty() {
            bad!(
                "network.inbound names entry points it does not have: {}",
                list(stray)
            );
        }
        if self.sandbox.windows_web_calls && &*net.web != "public" {
            bad!(
                "sandbox.windows_web_calls carries a program's own connections to the public web: it needs network.web: public"
            );
        }
        let shown = |p: &EntryPoint| self.sandbox.preview || p.terminal;
        if self.entry_points.iter().any(|p| p.exposes && !shown(p)) {
            bad!(
                "an entry point that exposes a port has sandbox.preview or a terminal of its own (its bridge carries the port in)"
            );
        }
        if self
            .account_use
            .values()
            .any(|u| u.required && u.why.is_empty())
        {
            bad!("account_use says what a required account is needed for (why)");
        }
        for p in &self.entry_points {
            let extra = strs(&p.service_accounts).filter(|a| !self.has_account(a));
            let extra: Vec<&str> = extra.collect();
            if !extra.is_empty() {
                bad!(
                    "entry point {}: its service_accounts {} are not among the accounts the entry declares",
                    repr(&p.id),
                    list(extra)
                );
            }
        }
        let models = self.models.as_ref();
        let speaks = |m: &std::sync::Arc<Models>| {
            matches!(&*m.protocol, "anthropic-messages" | "openai-responses")
        };
        if net.hosted_search && !models.is_some_and(speaks) {
            bad!(
                "network.hosted_search is for an entry whose requests speak Anthropic Messages or the OpenAI Responses API, whose web_search Haskap can bound per request and record"
            );
        }
        if let Some(m) = models {
            if &*m.protocol == "none" && m.connections.values().any(|r| &**r != "unsupported") {
                bad!("an entry that calls no model routes no connection");
            }
            if m.max_connections.0 > 1 && self.agents.len() < 2 {
                bad!(
                    "only an orchestrator with two host agents (agents) takes a second connection (models.max_connections)"
                );
            }
        }
        Ok(())
    }

    // A model cache is kept beside an installation of the entry's own (so Uninstall removes it with it), is
    // filled from a host the entry reaches, and is the only place its run's cache variables point to.
    fn cache_sound(&self) -> Sound {
        let Some(cache) = &self.cache else {
            return Ok(());
        };
        let removable: Vec<String> = Python::attach(|py| {
            let all = from(py, "harness.entries.install", "REMOVABLE")?;
            all.try_iter()?
                .map(|m| m?.extract())
                .collect::<PyResult<_>>()
        })?;
        if !removable.iter().any(|m| **m == *self.install.method) {
            bad!(
                "a model cache (cache) is kept beside an installation of the entry's own, removed with it (install.method {})",
                removable.join(", ")
            );
        }
        let source = CACHE_SOURCES
            .iter()
            .find(|(holds, _)| *holds == &*cache.holds);
        let source = source.map_or("", |(_, host)| host);
        if !has(&self.network.hosts, source) && &*self.network.web != "public" {
            bad!(
                "a {} cache is filled from {source}, which its network.hosts must name",
                cache.holds.word()
            );
        }
        let sets = |k: &str| {
            let pack = self.pack.as_ref();
            pack.is_some_and(|p| p.env.has(k) || p.platform_env.values().any(|e| e.has(k)))
        };
        let clash: Vec<&str> = CACHE_ENV.into_iter().filter(|k| sets(k)).collect();
        if !clash.is_empty() {
            bad!(
                "pack.env sets {}, which its model cache sets",
                clash.join(", ")
            );
        }
        Ok(())
    }

    // A skill pack has its hosts' model routes and install, a source of its own, entry points that each use a
    // host's (or are its project's own, with no model), and a risk tier no lower than its riskiest skill's; any
    // other entry has none of a pack's parts.
    fn pack_sound(&self) -> Sound {
        let uses = self
            .entry_points
            .iter()
            .filter(|e| !e.uses.is_empty())
            .count();
        let is_pack = &*self.kind == "skill-pack";
        let method = &*self.install.method;
        if self.sandbox.stack.is_some() && !is_pack {
            bad!("a service stack (sandbox.stack) is given to a skill pack only so far");
        }
        let mode = &*self.kind == "own-client" && self.pack.is_some();
        if !is_pack && !mode {
            if self.pack.is_some() || self.models.is_none() || uses > 0 || method == "none" {
                bad!(
                    "pack, entry points that use a host's, install.method none and a missing models are for a skill pack only (and an own client's agent mode: its pack and the entry points its hosts run); every other entry routes its own models"
                );
            }
            return Ok(());
        }
        let own = self.pack.as_ref().map(|p| !p.controls.is_empty());
        if mode {
            // An own client's agent mode: its own program's entry points and models beside the entry points its
            // hosts run, with the controls they deliver.
            if self.models.is_none()
                || method == "none"
                || uses == 0
                || uses == self.entry_points.len()
                || own != Some(true)
                || self.source.is_none()
            {
                bad!(
                    "an own client's agent mode (pack) keeps its own models, install and entry points beside one or more that use a host's, and names the controls those deliver (pack.controls)"
                );
            }
        } else if own != Some(false) || self.models.is_some() || self.source.is_none() {
            bad!(
                "a skill pack names its hosts and skills (pack), keeps its pinned source (source), and has no models of its own, nor pack.controls (its controls are its hosts')"
            );
        } else if uses == 0
            || self
                .entry_points
                .iter()
                .any(|e| e.uses.is_empty() && e.controls.is_empty())
        {
            // Beside them it may have entry points of its own (EntryPoint.controls).
            bad!(
                "each entry point of a skill pack uses one of its hosts', but one of its own (argv or shim), which calls no model (model: false) and says its controls"
            );
        }
        let Some(pack) = &self.pack else {
            return Ok(());
        };
        let odd = |(i, w): (&str, &Str)| {
            !(named(i, "a-z0-9", "a-z0-9-", 63) && i.len() > 1) || *i == *self.id || !says(w)
        };
        if pack.requires.iter().any(odd) {
            bad!(
                "pack.requires names the vendor programs it needs by their ids, each with what it asks of the person in words"
            );
        }
        let python = !pack.python.is_empty();
        let locked = method == "release" && !self.install.lockfile.is_empty();
        if python && method != "pip-venv" && !locked {
            bad!(
                "a skill pack's pack.python is its own Python environment (install.method pip-venv, or a release with a lockfile)"
            );
        }
        if pack.python_source && !(python && &*self.install.source_use == "path") {
            bad!(
                "pack.python_source puts the source of a project run from it (install.source_use: path) on its own pack.python's path"
            );
        }
        if strs(&pack.accounts_apart).any(|a| !self.has_account(a)) {
            bad!(
                "pack.accounts_apart names accounts of the entry that its host's jail is not given"
            );
        }
        if let Some(c) = &pack.checkout {
            let more = (!c.optional.is_empty()).then_some(&c.optional);
            let sets = c.data.values().chain(more).map(|d| &**d);
            let stray = sorted(sets.filter(|d| !self.install.optional_data.has(d)));
            if !stray.is_empty() {
                bad!(
                    "pack.checkout names optional data it does not have: {}",
                    list(stray)
                );
            }
        }
        // A skill pack's container tools run on its own pinned images, given through the container engine: it
        // needs the engine exactly when it has them, and each names one of its engine_images.
        let engine = self
            .sandbox
            .needs
            .iter()
            .any(|n| &**n == "container-engine");
        if pack.container_tools.is_empty() == engine {
            bad!(
                "a skill pack needs the container engine (sandbox.needs container-engine) exactly when it has pack.container_tools"
            );
        }
        let has_image = |image: &Str| self.sandbox.engine_images.iter().any(|i| i.r#ref == *image);
        let stray = pack
            .container_tools
            .iter()
            .filter(|(_, t)| !has_image(&t.image));
        let stray = sorted(stray.map(|(n, _)| n));
        if !stray.is_empty() {
            bad!(
                "pack.container_tools {} name an image that is not one of its sandbox.engine_images",
                list(stray)
            );
        }
        self.programs_sound(pack, mode)?;
        if self.risk.tier.word() < pack.tier() {
            bad!(
                "risk.tier {} is below its riskiest skill's ({})",
                self.risk.tier.word(),
                pack.tier()
            );
        }
        if let Some(stack) = &self.sandbox.stack {
            if stack.egress && self.network.hosts.is_empty() {
                bad!("a service stack with egress names the hosts it reaches (network.hosts)");
            }
            if &*self.risk.tier == "R0" {
                // Its host drives the stack's programs (code its MCP server runs among them).
                bad!("a skill pack with a service stack is at least risk.tier R1");
            }
        }
        Ok(())
    }

    // A pack's tools and servers are its own installation's programs, installed as pinned: a release (an engine,
    // and the environment its MCP server runs in), or, for an engine that is Python alone, a hash-locked Python
    // environment, or for one that is Node packages, npm ci from its lockfile (the Excalidraw CLI).
    fn programs_sound(&self, pack: &Pack, mode: bool) -> Sound {
        let install = &self.install;
        let mounted = pack
            .container_tools
            .values()
            .flat_map(|t| t.mounts.values());
        let mounted: Vec<&Str> = mounted.collect();
        // (Its own program run by Haskap's shim of its name alone: DuckDB, started with its settings.)
        let by_shim: Vec<&str> = if pack.adapter_tools.is_empty() {
            Vec::new()
        } else {
            let places = pack.env.values();
            places
                .filter_map(|v| v.strip_prefix("{install}/"))
                .collect()
        };
        let everywhere = !pack.tools.is_empty()
            || !pack.mcp.is_empty()
            || !pack.python.is_empty()
            || !mounted.is_empty()
            || !by_shim.is_empty();
        if !everywhere && pack.platform_tools.is_empty() {
            if &*install.method != "none" {
                bad!(
                    "a skill pack installs nothing (install.method: none) unless it gives its host tools"
                );
            }
            return Ok(());
        }
        // (On each platform it gives them on: its tools and servers everywhere, its platform_tools on their own
        // platforms, each where install.platform_method says.)
        let on = if everywhere {
            self.platforms()
        } else {
            pack.platform_tools.keys().collect()
        };
        let sound = |p: &str| matches!(install.method_on(p), "release" | "pip-venv" | "npm-ci");
        if !on.iter().all(|p| sound(p)) {
            bad!(
                "a skill pack with tools installs them as a release (install.method: release), a Python environment (pip-venv) or Node packages (npm-ci)"
            );
        }
        let released = &*install.method == "release"
            || install.platform_method.values().any(|m| &**m == "release");
        if !released || mode {
            return Ok(());
        }
        let main = (!install.programs.has("")).then_some(("", &install.program));
        for (plat, prog) in main.into_iter().chain(install.programs.iter()) {
            // Its program on each platform is one of its tools there (an own client's is its own program, run by
            // its own entry points). (An MCP server's command on Windows is its Windows build: the name with
            // .exe.) One run by Haskap's own shim of its name (pack.adapter_tools), which pack.env tells where
            // it is (VHS), is one too. On Windows a tool is also its .exe or .bat (harness.entries.packs.tools
            // finds either where the name alone is not there).
            let windows = plat.starts_with("windows");
            let is = |given: &str, ends: &[&str]| {
                *given == **prog
                    || (windows
                        && ends
                            .iter()
                            .any(|e| prog.strip_suffix(e).is_some_and(|p| p == given)))
            };
            let commands = pack.mcp.values().map(|s| {
                let own = s.platform_commands.get(plat).filter(|_| !plat.is_empty());
                own.unwrap_or(&s.command)
            });
            let there: Vec<&Str> = if plat.is_empty() {
                pack.platform_tools
                    .values()
                    .flat_map(|t| t.values())
                    .collect()
            } else {
                let tools = pack.platform_tools.get(plat);
                tools.into_iter().flat_map(|t| t.values()).collect()
            };
            let given = pack.tools.values().any(|t| is(t, &[".exe", ".bat"]))
                || commands.into_iter().any(|c| is(c, &[".exe"]))
                || there.iter().any(|t| is(t, &[]))
                || by_shim.iter().any(|p| is(p, &[".exe"]));
            if !given && !mounted.iter().any(|rel| is_below(prog, rel)) {
                bad!(
                    "a skill pack's install.program must be one of its tools (or a file of a folder its container tools mount, or of the bootstrapper its account seeds)"
                );
            }
        }
        Ok(())
    }
}

impl Model for EntryManifest {
    // Returns: ``given`` without its skill pack's container tools where this platform's needs
    //   (sandbox.platform_needs) leave the container engine out, as its engine images are (Sandbox): there its
    //   programs are its own installation's (pack.platform_tools).
    fn before(given: &Value) -> Result<Option<Value>, Bad> {
        let Some(pack) = given.get("pack").filter(|p| p.map().is_some()) else {
            return Ok(None);
        };
        let needs = given.get("sandbox").and_then(|s| s.get("platform_needs"));
        let tools = pack.get("container_tools");
        let Some(needs) = needs.filter(|n| n.map().is_some()) else {
            return Ok(None);
        };
        if !tools.map_or(Ok(false), Value::truthy)? {
            return Ok(None);
        }
        let Some(own) = needs.get(&here()?) else {
            return Ok(None);
        };
        if own.truthy()? && holds(own, "container-engine")? {
            return Ok(None);
        }
        Ok(Some(given.with("pack", pack.without("container_tools"))))
    }

    fn check(&self) -> Sound {
        let mut wrong = injection::problems(self);
        wrong.extend(signal_rules::problems(self));
        if !wrong.is_empty() {
            bad!("{}", wrong.join("; "));
        }
        self.points_sound()?;
        self.limits_sound()?;
        self.source_sound()?;
        self.parts_sound()?;
        if self.install.accept.is_some() && self.source.is_none() {
            bad!("install.accept's licence text is a file of the entry's pinned source");
        }
        if twice(self.entry_points.iter().map(|e| &e.id)) {
            bad!("entry point ids must be unique");
        }
        self.search_sound()?;
        self.accounts_sound()?;
        self.network_sound()?;
        self.cache_sound()?;
        self.pack_sound()
    }
}
