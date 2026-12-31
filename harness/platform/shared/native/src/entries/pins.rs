// harness/platform/shared/native/src/entries/pins.rs
// Purpose: What an installation of a catalog entry is pinned by beyond its commit: its lockfiles, downloads, builds and
//   tools as one sha256. It is kept while the entry, the files read for it and the tools asked for are what they were:
//   the Catalog asks for every entry's at once.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/install.py and cuda_toolchain.py.

use std::collections::{BTreeSet, HashMap};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime};

use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyBool, PyBytes, PyDict, PyInt, PyList, PyString, PyTuple};

use crate::data::{Any, Dict, below, items, string};
use crate::disk::refused_at;
use crate::py::{Text, error_of};

// How a file was when it was read: which it is, its size and when it last changed. None: it was not there.
type Stamp = Option<(u64, u64, Option<SystemTime>, i128)>;

fn stamp(path: &Path) -> Stamp {
    let is = fs::metadata(path).ok()?;
    #[cfg(unix)]
    let (own, changed) = {
        use std::os::unix::fs::MetadataExt;
        let at = i128::from(is.ctime()) * 1_000_000_000 + i128::from(is.ctime_nsec());
        (is.ino() ^ is.dev().rotate_left(48), at)
    };
    #[cfg(not(unix))]
    let (own, changed) = {
        use std::os::windows::fs::MetadataExt;
        (is.creation_time(), i128::from(is.last_write_time()))
    };
    Some((own, is.len(), is.modified().ok(), changed))
}

// Returns: Whether what was read of a file with stamp ``of`` may be kept: one changed just now could change again
//   without its time showing it.
fn is_settled(of: &Stamp) -> bool {
    let Some((_, _, changed, _)) = of else {
        return true;
    };
    let now = SystemTime::now();
    changed.is_some_and(|at| {
        now.duration_since(at)
            .is_ok_and(|d| d > Duration::from_secs(2))
    })
}

// A question to a function of Haskap's own (module, function, what it is asked) and its answer.
struct Asked(&'static str, &'static str, Py<PyTuple>, Py<PyAny>);

// What an answer follows from.
#[derive(Default)]
struct Facts {
    files: Vec<(PathBuf, Stamp)>,
    asked: Vec<Asked>,
}

fn call<'py>(
    module: &str,
    function: &str,
    of: &Bound<'py, PyTuple>,
) -> PyResult<Bound<'py, PyAny>> {
    of.py().import(module)?.getattr(function)?.call1(of)
}

impl Facts {
    // Notes that file ``path`` is part of what is worked out, before it is read.
    fn saw(&mut self, path: PathBuf) {
        let of = stamp(&path);
        self.files.push((path, of));
    }

    // Returns: What Haskap's own ``function`` of ``module`` answers to ``of``.
    fn ask<'py>(
        &mut self,
        module: &'static str,
        function: &'static str,
        of: Bound<'py, PyTuple>,
    ) -> PyResult<Any<'py>> {
        let answer = call(module, function, &of)?;
        let asked = Asked(module, function, of.unbind(), answer.clone().unbind());
        self.asked.push(asked);
        Ok(answer)
    }

    fn may_be_kept(&self) -> bool {
        self.files
            .iter()
            .all(|(path, of)| is_settled(of) && stamp(path) == *of)
    }

    fn still_hold(&self, py: Python<'_>) -> PyResult<bool> {
        if self.files.iter().any(|(path, of)| stamp(path) != *of) {
            return Ok(false);
        }
        for Asked(module, function, of, answer) in &self.asked {
            if !call(module, function, of.bind(py)).is_ok_and(|now| now.eq(answer).unwrap_or(false))
            {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

// Returns: The sha256 (hex) of ``data``.
fn sha256<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyString>> {
    let made = py
        .import("hashlib")?
        .call_method1("sha256", (PyBytes::new(py, data),))?;
    Ok(made.call_method0("hexdigest")?.cast_into()?)
}

// Returns: The sha256 (hex) of the file at ``path``. Errors: Python's OSError.
fn file_sha256<'py>(
    py: Python<'py>,
    path: PathBuf,
    facts: &mut Facts,
) -> PyResult<Bound<'py, PyString>> {
    let held = fs::read(&path).map_err(|e| refused_at(&e, &path));
    facts.saw(path);
    sha256(py, &held?)
}

// Writes ``text`` as json.dumps does: plain ASCII, everything else escaped.
fn quoted(text: &Text, out: &mut Vec<u8>) {
    out.push(b'"');
    let bytes: &[u8] = text.as_ref();
    let unit = |u: u16, out: &mut Vec<u8>| out.extend(format!("\\u{u:04x}").bytes());
    let mut half = 0u16;
    for chunk in bytes.utf8_chunks() {
        for c in chunk.valid().chars() {
            match c {
                '"' => out.extend(b"\\\""),
                '\\' => out.extend(b"\\\\"),
                '\n' => out.extend(b"\\n"),
                '\r' => out.extend(b"\\r"),
                '\t' => out.extend(b"\\t"),
                '\x08' => out.extend(b"\\b"),
                '\x0c' => out.extend(b"\\f"),
                ' '..='~' => out.push(c as u8),
                _ => c
                    .encode_utf16(&mut [0; 2])
                    .iter()
                    .for_each(|u| unit(*u, out)),
            }
        }
        // (Half of a pair, which Python's text may hold: three bytes, each told as its own.)
        for b in chunk.invalid() {
            half = match b {
                0xED => 0xD,
                _ => (half << 6) | u16::from(b & 0x3F),
            };
            if half >= 0xD000 {
                unit(half, out);
            }
        }
    }
    out.push(b'"');
}

// Writes ``value`` as json.dumps(value, sort_keys=True) does. With ``by_content``, the address of each file that its
//   content already pins (a "url" beside its "sha256" or, for a gated Hub file, its git object id) is left out: a file
//   moved to another address with the same bytes is the same installation.
fn write(value: &Any<'_>, by_content: bool, out: &mut Vec<u8>, depth: usize) -> PyResult<()> {
    let depth = below(depth)?;
    if let Ok(text) = value.cast::<PyString>() {
        quoted(&text.extract()?, out);
    } else if let Ok(dict) = value.cast::<PyDict>() {
        let pinned = by_content
            && dict.contains("url")?
            && (dict.contains("sha256")? || dict.contains("oid")?);
        let mut held: Vec<(Text, Any<'_>)> = Vec::with_capacity(dict.len());
        for (key, value) in dict.iter() {
            let key: Text = key.extract()?;
            if !(pinned && key.is("url")) {
                held.push((key, value));
            }
        }
        held.sort_by(|a, b| a.0.cmp(&b.0));
        out.push(b'{');
        for (n, (key, value)) in held.iter().enumerate() {
            if n > 0 {
                out.extend(b", ");
            }
            quoted(key, out);
            out.extend(b": ");
            write(value, by_content, out, depth)?;
        }
        out.push(b'}');
    } else if value.is_instance_of::<PyList>() || value.is_instance_of::<PyTuple>() {
        out.push(b'[');
        for (n, one) in value.try_iter()?.enumerate() {
            if n > 0 {
                out.extend(b", ");
            }
            write(&one?, by_content, out, depth)?;
        }
        out.push(b']');
    } else if let Ok(is) = value.cast::<PyBool>() {
        out.extend(if is.is_true() { &b"true"[..] } else { b"false" });
    } else if value.is_exact_instance_of::<PyInt>() {
        out.extend_from_slice(string(value)?.as_ref());
    } else {
        // (A fraction, None, or what json refuses.)
        out.extend(crate::py::dumps(value)?.to_str()?.bytes());
    }
    Ok(())
}

fn digest<'py>(value: &Any<'py>, by_content: bool) -> PyResult<Bound<'py, PyString>> {
    let mut text = Vec::new();
    write(value, by_content, &mut text, 0)?;
    sha256(value.py(), &text)
}

// Returns: The sha256 of ``pinned`` written as JSON, its keys sorted.
#[pyfunction]
fn json_sha256<'py>(pinned: &Any<'py>) -> PyResult<Bound<'py, PyString>> {
    digest(pinned, false)
}

// An entry (harness.entries.registry.Entry), with what is read for its pin noted.
struct Reading<'a, 'py> {
    entry: &'a Any<'py>,
    // Its manifest's install section.
    m: Any<'py>,
    adapter: PathBuf,
    source: Option<PathBuf>,
    // Where the lockfiles of the release the person upgraded it to are.
    own: Option<PathBuf>,
    facts: Facts,
}

const INSTALL: &str = "harness.entries.install";

impl<'a, 'py> Reading<'a, 'py> {
    fn new(entry: &'a Any<'py>) -> PyResult<Self> {
        let path = |name: &str| -> PyResult<Option<PathBuf>> {
            let held = entry.getattr_opt(name)?.filter(|p| !p.is_none());
            held.map(|p| p.extract()).transpose()
        };
        Ok(Reading {
            entry,
            m: entry.getattr("manifest")?.getattr("install")?,
            adapter: entry.getattr("adapter_dir")?.extract()?,
            source: path("source_dir")?,
            own: path("lock_dir")?,
            facts: Facts::default(),
        })
    }

    fn py(&self) -> Python<'py> {
        self.m.py()
    }

    // Returns: Field ``name`` of the install section when it says something.
    fn said(&self, name: &str) -> PyResult<Option<Any<'py>>> {
        let value = self.m.getattr(name)?;
        Ok(value.is_truthy()?.then_some(value))
    }

    fn sha(&mut self, path: PathBuf) -> PyResult<Bound<'py, PyString>> {
        file_sha256(self.py(), path, &mut self.facts)
    }

    fn adapter_sha(&mut self, name: &Any<'py>) -> PyResult<Bound<'py, PyString>> {
        self.sha(self.adapter.join(name.extract::<PathBuf>()?))
    }

    // Returns: The sha256 of its Python lockfile ``name``: of the release the person upgraded it to, when it has one of
    //   its own, else its adapter's.
    fn lock_sha(&mut self, name: &Any<'py>) -> PyResult<Bound<'py, PyString>> {
        let name: PathBuf = name.extract()?;
        if let Some(own) = &self.own {
            let own = own.join(&name);
            if own.is_file() {
                return self.sha(own);
            }
            self.facts.saw(own);
        }
        self.sha(self.adapter.join(name))
    }

    // Returns: The adapter's own files ``names``, each by its sha256.
    fn adapter_files(&mut self, names: BTreeSet<Text>, prefix: &str) -> PyResult<Dict<'py>> {
        let all = PyDict::new(self.py());
        for name in names {
            let held: &[u8] = name.as_ref();
            let path = crate::disk::path_of(held.strip_prefix(prefix.as_bytes()).unwrap_or(held));
            all.set_item(&name, self.sha(self.adapter.join(path))?)?;
        }
        Ok(all)
    }

    // Returns: What pins its web frontends: what each builds from, its lockfile and its scripts.
    fn node_builds(&mut self) -> PyResult<Bound<'py, PyList>> {
        let all = PyList::empty(self.py());
        for build in items(&self.m.getattr("node_builds")?)? {
            let made = build.call_method0("model_dump")?.cast_into::<PyDict>()?;
            let lock = self
                .adapter
                .join(build.getattr("lockfile")?.extract::<PathBuf>()?);
            made.set_item("lockfile_sha256", self.sha(lock.clone())?)?;
            made.set_item(
                "package_sha256",
                self.sha(lock.with_file_name("package.json"))?,
            )?;
            all.append(made)?;
        }
        Ok(all)
    }

    // Returns: The sha256 of its Node packages' pin: its lock and the package.json beside it.
    fn node_packages(&mut self) -> PyResult<Bound<'py, PyString>> {
        let lock = self
            .adapter
            .join(self.m.getattr("node_packages")?.extract::<PathBuf>()?);
        let mut both = Vec::new();
        for path in [lock.with_file_name("package.json"), lock] {
            let one: String = self.sha(path)?.extract()?;
            let raw = one.as_bytes().as_chunks::<2>().0.iter();
            both.extend(
                raw.filter_map(|two| u8::from_str_radix(std::str::from_utf8(two).ok()?, 16).ok()),
            );
        }
        sha256(self.py(), &both)
    }

    // Returns: The sha256 of each pinned build tool in ``names``, by name.
    fn tools(&mut self, names: &Any<'py>) -> PyResult<Dict<'py>> {
        let all = PyDict::new(self.py());
        for name in names.try_iter()? {
            let name = name?;
            all.set_item(&name, self.tool(&name)?)?;
        }
        Ok(all)
    }

    fn tool(&mut self, name: &Any<'py>) -> PyResult<Any<'py>> {
        let of = PyTuple::new(self.py(), [name])?;
        let declared = self
            .facts
            .ask("harness.runtime.toolchains", "declared_one", of)?;
        declared.call_method1("get", ("sha256", ""))
    }

    fn interpreter(&mut self, version: &Any<'py>) -> PyResult<Any<'py>> {
        let of = PyTuple::new(self.py(), [version])?;
        self.facts.ask(INSTALL, "_pinned_interpreter", of)
    }

    // Returns: What pins its other Python environments, by name: each file's sha256, its Python (and the pinned
    //   interpreter it is built from), and for one with source builds the pinned build tools and the CMake toolchain file.
    fn environments(&mut self) -> PyResult<Dict<'py>> {
        let py = self.py();
        let builds = py.import("harness.entries.py_source_build")?;
        let all = PyDict::new(py);
        let mut named: Vec<(Text, Any<'py>)> = Vec::new();
        for (name, env) in self.m.getattr("environments")?.cast::<PyDict>()?.iter() {
            named.push((name.extract()?, env));
        }
        named.sort_by(|a, b| a.0.cmp(&b.0));
        for (name, env) in named {
            let said = |name: &str| -> PyResult<Option<Any<'py>>> {
                let value = env.getattr(name)?;
                Ok(value.is_truthy()?.then_some(value))
            };
            let version = said("python")?.map_or_else(|| self.m.getattr("python"), Ok)?;
            let one = PyDict::new(py);
            one.set_item("python", &version)?;
            one.set_item("interpreter", self.interpreter(&version)?)?;
            if said("layered")?.is_some() {
                one.set_item("layered", true)?;
            }
            for key in ["gpu", "with_data"] {
                if let Some(value) = said(key)? {
                    one.set_item(key, value)?;
                }
            }
            for key in ["preload", "build_path"] {
                if let Some(value) = said(key)? {
                    one.set_item(key, PyList::new(py, items(&value)?)?)?;
                }
            }
            for key in ["lockfile", "builds", "build_requirements"] {
                if let Some(file) = said(key)? {
                    one.set_item(key, self.adapter_sha(&file)?)?;
                }
            }
            if let Some(file) = said("builds")? {
                let tools = self.tools(&builds.getattr("TOOLS")?)?;
                let path = self.entry.getattr("adapter_dir")?.div(file)?;
                if builds.call_method1("uses_node", (path,))?.is_truthy()? {
                    // A web client built with the pinned Node (a builds line's --npm).
                    let node = PyString::new(py, "node").into_any();
                    tools.set_item("node", self.tool(&node)?)?;
                }
                one.set_item("build_tools", tools)?;
                let cmake = builds.getattr("CMAKE_TOOLCHAIN")?.extract()?;
                one.set_item("cmake_toolchain", self.sha(cmake)?)?;
            }
            if let Some(cuda) = said("cuda")? {
                // Its CUDA build toolchain's packages (config/cuda-toolchains.yaml), by sha256.
                let module = "harness.entries.cuda_toolchain";
                let of = PyTuple::new(py, [&cuda])?;
                let pin = self.facts.ask(module, "pin", of).map_err(|e| {
                    let class = py.import(module).and_then(|m| m.getattr("ToolchainError"));
                    if class.is_ok_and(|c| e.is_instance(py, &c)) {
                        refused(&format!("refused: {}", e.value(py)))
                    } else {
                        e
                    }
                })?;
                let named = PyDict::new(py);
                named.set_item(cuda, pin)?;
                one.set_item("cuda_toolchain", named)?;
            }
            all.set_item(name, one)?;
        }
        if let Some(file) = self.said("source_builds")? {
            // Its main environment's own source builds.
            let one = PyDict::new(py);
            one.set_item("builds", self.adapter_sha(&file)?)?;
            match self.said("source_build_requirements")? {
                Some(file) => one.set_item("build_requirements", self.adapter_sha(&file)?)?,
                None => one.set_item("build_requirements", "")?,
            }
            one.set_item("build_tools", self.tools(&builds.getattr("TOOLS")?)?)?;
            let cmake = builds.getattr("CMAKE_TOOLCHAIN")?.extract()?;
            one.set_item("cmake_toolchain", self.sha(cmake)?)?;
            all.set_item("(main)", one)?;
        }
        Ok(all)
    }

    // Returns: Each of ``of`` as its manifest has it, defaults left out.
    fn dumped(&self, of: &Any<'py>) -> PyResult<Bound<'py, PyList>> {
        let how = PyDict::new(self.py());
        how.set_item("exclude_defaults", true)?;
        let all = PyList::empty(self.py());
        for one in items(of)? {
            all.append(one.call_method("model_dump", (), Some(&how))?)?;
        }
        Ok(all)
    }

    // Returns: What pins a release: its downloads and program as the manifest names them (every platform, so the folder
    //   is named the same on every computer), its builds with their tools, and its environments.
    fn release(&mut self) -> PyResult<Dict<'py>> {
        let py = self.py();
        // Defaults left out, so a field added later with its default moves no pin.
        let how = PyDict::new(py);
        let of = ["release", "program", "data", "extra", "builds"];
        how.set_item("include", pyo3::types::PySet::new(py, of)?)?;
        how.set_item("exclude_defaults", true)?;
        let pinned = self.m.call_method("model_dump", (), Some(&how))?;
        let pinned = pinned.cast_into::<PyDict>()?;
        if let Some(builds) = self.said("builds")? {
            // What its builds run with: the pinned tools they name, by their sha256.
            let of = PyTuple::new(py, [self.entry])?;
            let tools = self
                .facts
                .ask("harness.entries.source_build", "tools_pin", of)?;
            pinned.set_item("build_tools", tools)?;
            // And the adapter's own files its builds are given, by content.
            let mut given = BTreeSet::new();
            for here in items(&builds.call_method0("values")?)? {
                for build in items(&here)? {
                    for file in items(&build.getattr("adapter_files")?)? {
                        given.insert(file.extract()?);
                    }
                }
            }
            if !given.is_empty() {
                pinned.set_item("build_adapter_files", self.adapter_files(given, "")?)?;
            }
        }
        if let Some(file) = self.said("lockfile")? {
            // A release with a Python environment of its own: its lockfile pins it too.
            pinned.set_item("lockfile_sha256", self.lock_sha(&file)?)?;
            pinned.set_item("python", self.m.getattr("python")?)?;
        }
        if let (Some(file), Some(source)) = (self.said("node_lockfile")?, self.source.clone()) {
            // Its Node packages: the project's own lock in its pinned source.
            let lock = source.join(file.extract::<PathBuf>()?);
            pinned.set_item("node_lockfile_sha256", self.sha(lock)?)?;
        }
        if self.said("node_packages")?.is_some() {
            pinned.set_item("node_packages_sha256", self.node_packages()?)?;
        }
        if self.said("environments")?.is_some() || self.said("source_builds")?.is_some() {
            pinned.set_item("environments", self.environments()?)?;
        }
        if self.said("node_builds")?.is_some() {
            pinned.set_item("node_builds", self.node_builds()?)?;
        }
        if let Some(builds) = self.said("bun_builds")? {
            // Its Bun builds: what each runs (the source commit pins its folder and its bun.lock, which pins every
            // package), and the adapter's own files its steps copy in ("{adapter}/..."), by content.
            let (dumped, mut given) = (PyList::empty(py), BTreeSet::new());
            for build in items(&builds)? {
                dumped.append(build.call_method0("model_dump")?)?;
                let mut steps = items(&build.getattr("steps")?)?;
                for more in items(&build.getattr("platform_steps")?.call_method0("values")?)? {
                    steps.extend(items(&more)?);
                }
                for word in steps
                    .iter()
                    .map(items)
                    .collect::<PyResult<Vec<_>>>()?
                    .concat()
                {
                    let word: Text = word.extract()?;
                    if word.starts_with("{adapter}/") {
                        given.insert(word);
                    }
                }
            }
            pinned.set_item("bun_builds", dumped)?;
            let files = self.adapter_files(given, "{adapter}/")?;
            pinned.set_item("bun_adapter_files", files)?;
        }
        Ok(pinned)
    }

    // Returns: The sha256 of what pins its installation; "" for one without a lockfile.
    fn pin(&mut self) -> PyResult<Bound<'py, PyString>> {
        let py = self.py();
        if crate::data::is(&self.m.getattr("method")?, "release") {
            return digest(&self.release()?.into_any(), true);
        }
        let Some(file) = self.said("lockfile")? else {
            return Ok(PyString::new(py, ""));
        };
        let lock = self.lock_sha(&file)?;
        let pinned = PyDict::new(py);
        pinned.set_item("lockfile_sha256", &lock)?;
        let interpreter = self.interpreter(&self.m.getattr("python")?)?;
        if interpreter.is_truthy()? {
            // The pinned Python it is built from (config/toolchains.yaml), by version and release, the same on every
            // computer.
            pinned.set_item("interpreter", interpreter)?;
        }
        if let Some(data) = self.said("data")? {
            pinned.set_item("data", self.dumped(&data)?)?;
        }
        if let Some(extra) = self.said("extra")? {
            // Its per-platform data files, every platform's.
            let all = PyDict::new(py);
            for (platform, files) in extra.cast::<PyDict>()?.iter() {
                all.set_item(platform, self.dumped(&files)?)?;
            }
            pinned.set_item("extra", all)?;
        }
        // Its environment records the upstream folder as its install of the project; its platform's optional packages are
        // part of it (npm ci without --omit=optional).
        for key in ["record_source", "optional_packages"] {
            if self.said(key)?.is_some() {
                pinned.set_item(key, true)?;
            }
        }
        if self.said("node_packages")?.is_some() {
            pinned.set_item("node_packages_sha256", self.node_packages()?)?;
        }
        if self.said("environments")?.is_some() || self.said("source_builds")?.is_some() {
            pinned.set_item("environments", self.environments()?)?;
        }
        if let Some(build) = self.said("build")? {
            // The build scripts selected change what the installation holds (their own code is in the pinned source commit).
            pinned.set_item("build", PyList::new(py, items(&build)?)?)?;
        }
        if self.said("node_builds")?.is_some() {
            pinned.set_item("node_builds", self.node_builds()?)?;
        }
        if pinned.len() == 1 {
            // (Unchanged for an environment without any of these, so no existing pin moves.)
            return Ok(lock);
        }
        digest(&pinned.into_any(), true)
    }
}

fn refused(why: &str) -> PyErr {
    error_of("harness.runtime.toolchain_install", "InstallError", why)
}

// Where an entry's files are: its adapter, its source, the lockfiles of the release it was upgraded to.
type Where = (PathBuf, Option<PathBuf>, Option<PathBuf>);

struct Pin {
    // The manifest it was worked out from, held so that no other takes its place. (Its install section is no way to
    // tell: a part of a manifest is a new object each time it is asked for.)
    of: Py<PyAny>,
    facts: Facts,
    pin: Py<PyString>,
}

// The pins worked out so far, each while what it follows from is the same.
#[pyclass(frozen)]
#[derive(Default)]
struct Pins(Mutex<HashMap<Where, Pin>>);

#[pymethods]
impl Pins {
    #[new]
    fn new() -> Self {
        Pins::default()
    }

    // Returns: What pins the installation of ``entry`` beyond its commit (harness.entries.install.lock_sha256).
    fn of(&self, py: Python<'_>, entry: &Bound<'_, PyAny>) -> PyResult<Py<PyString>> {
        let mut reading = Reading::new(entry)?;
        let manifest = entry.getattr("manifest")?;
        let place: Where = (
            reading.adapter.clone(),
            reading.source.clone(),
            reading.own.clone(),
        );
        let lock = || {
            let held = self.0.lock_py_attached(py);
            held.unwrap_or_else(|e| e.into_inner())
        };
        // (Taken out while it is judged: asking runs Haskap's own code, which may ask here again.)
        let known = lock().remove(&place);
        if let Some(known) = known
            && known.of.is(&manifest)
            && known.facts.still_hold(py)?
        {
            let pin = known.pin.clone_ref(py);
            lock().insert(place, known);
            return Ok(pin);
        }
        let pin = reading.pin()?.unbind();
        if reading.facts.may_be_kept() {
            let made = Pin {
                of: manifest.unbind(),
                facts: reading.facts,
                pin: pin.clone_ref(py),
            };
            lock().insert(place, made);
        }
        Ok(pin)
    }
}

// Returns: What pins the other Python environments of ``entry`` (install.environments), by name.
#[pyfunction]
fn environments_pin<'py>(entry: &Bound<'py, PyAny>) -> PyResult<Dict<'py>> {
    Reading::new(entry)?.environments()
}

type Made = (PathBuf, Stamp, Py<PyAny>);

// What was last made of a file, given again while the file is as it was.
#[pyclass(frozen)]
#[derive(Default)]
struct OfFile(Mutex<Option<Made>>);

#[pymethods]
impl OfFile {
    #[new]
    fn new() -> Self {
        OfFile::default()
    }

    // Returns: What ``make`` gives for the file at ``path`` as it is now: its own object each time, not to be changed.
    fn get(&self, py: Python<'_>, path: PathBuf, make: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
        let lock = || {
            let held = self.0.lock_py_attached(py);
            held.unwrap_or_else(|e| e.into_inner())
        };
        let now = stamp(&path);
        if let Some((had, of, made)) = &*lock()
            && *had == path
            && *of == now
        {
            return Ok(made.clone_ref(py));
        }
        let made = make.call0()?.unbind();
        let keep = now.is_some() && is_settled(&now) && stamp(&path) == now;
        *lock() = keep.then(|| (path, now, made.clone_ref(py)));
        Ok(made)
    }
}

// What harness/entries/install.py and cuda_toolchain.py call.
#[pymodule(name = "pins")]
pub mod part {
    #[pymodule_export]
    use super::{OfFile, Pins, environments_pin, json_sha256};
}
