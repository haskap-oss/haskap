// harness/platform/shared/native/src/paths.rs
// Purpose: Haskap's folders as harness/paths.py worked them out, given again while nothing they follow from
//   has changed; and where a path really leads, its links followed.
// Used by: harness/paths.py, files.rs.

use std::collections::HashMap;
use std::ffi::OsString;
use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;

use pyo3::exceptions::PyValueError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::{MutexExt, PyOnceLock};
use pyo3::types::PyDict;

// What the folders follow from besides the environment: the program this process runs, by which
// harness.paths.ad_hoc judges it (its file, and whether python -m still looks for it).
#[derive(Default)]
struct Program {
    file: Option<Py<PyAny>>,
    sought: bool,
}

impl Program {
    // Returns: The program now.
    fn now(py: Python<'_>) -> PyResult<Self> {
        let main = modules(py)?.get_item(intern!(py, "__main__"))?;
        let file = main.and_then(|m| m.getattr_opt(intern!(py, "__file__")).ok().flatten());
        let argv = sys(py)?.getattr_opt(intern!(py, "argv"))?;
        let first = argv.and_then(|a| a.get_item(0).ok());
        Ok(Program {
            file: file.map(Bound::unbind),
            sought: first.is_some_and(|a| a.extract::<&str>().is_ok_and(|a| a == "-m")),
        })
    }

    // Returns: Whether ``other`` is the same one (its file's very text, which a module keeps).
    fn is(&self, other: &Program) -> bool {
        let same = match (&self.file, &other.file) {
            (None, None) => true,
            (Some(a), Some(b)) => a.is(b),
            _ => false,
        };
        same && self.sought == other.sought
    }
}

#[derive(Default)]
struct Held {
    env: Vec<Option<OsString>>,
    program: Program,
    folders: HashMap<String, Py<PyAny>>,
}

// Folders by name, each kept while the environment variables ``names`` and the program stay what they were
// when it was worked out.
#[pyclass(frozen)]
struct Folders {
    names: Vec<String>,
    held: Mutex<Held>,
}

// Returns: Python's module sys.
fn sys(py: Python<'_>) -> PyResult<&Bound<'_, PyModule>> {
    static SYS: PyOnceLock<Py<PyModule>> = PyOnceLock::new();
    let found = SYS.get_or_try_init(py, || py.import("sys").map(Bound::unbind))?;
    Ok(found.bind(py))
}

// Returns: The modules loaded (sys.modules).
fn modules(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let all = sys(py)?.getattr(intern!(py, "modules"))?;
    Ok(all.cast_into()?)
}

// Returns: Whether pytest is loaded here: a test began after a folder was kept.
pub fn tested(py: Python<'_>) -> PyResult<bool> {
    let all = modules(py)?;
    Ok(all.contains(intern!(py, "pytest"))? || all.contains(intern!(py, "_pytest"))?)
}

#[pymethods]
impl Folders {
    #[new]
    fn new(names: Vec<String>) -> Self {
        Folders {
            names,
            held: Mutex::default(),
        }
    }

    // Returns: The folder kept as ``name``, or None when it is to be worked out (again).
    fn get(&self, py: Python<'_>, name: &str) -> PyResult<Option<Py<PyAny>>> {
        if tested(py)? {
            return Ok(None);
        }
        let program = Program::now(py)?;
        let held = self.held.lock_py_attached(py);
        let held = held.unwrap_or_else(|e| e.into_inner());
        let same = held.env.len() == self.names.len()
            && held.program.is(&program)
            && self
                .names
                .iter()
                .zip(&held.env)
                .all(|(name, had)| std::env::var_os(name) == *had);
        Ok(held
            .folders
            .get(name)
            .filter(|_| same)
            .map(|f| f.clone_ref(py)))
    }

    // Keeps ``folder`` as ``name``, and drops what was kept under another environment or program.
    fn keep(&self, py: Python<'_>, name: String, folder: Py<PyAny>) -> PyResult<()> {
        let env: Vec<_> = self.names.iter().map(std::env::var_os).collect();
        let program = Program::now(py)?;
        let held = self.held.lock_py_attached(py);
        let mut held = held.unwrap_or_else(|e| e.into_inner());
        if held.env != env || !held.program.is(&program) {
            *held = Held {
                env,
                program,
                folders: HashMap::new(),
            };
        }
        held.folders.insert(name, folder);
        Ok(())
    }
}

// Returns: ``path`` (an absolute one) with every link in it followed, as os.path.realpath gives it. What
//   does not exist stays as it is named, and so does all that follows a link that leads round to itself.
pub fn followed(path: &Path) -> std::io::Result<PathBuf> {
    // What is still to follow, last first: a part of a path, or the end of a link's own path.
    enum Part {
        Name(OsString),
        Up,
        Followed(PathBuf),
    }
    fn parts(of: &Path) -> Vec<Part> {
        let each = of.components().rev();
        each.filter_map(|c| match c {
            Component::Normal(name) => Some(Part::Name(name.into())),
            Component::ParentDir => Some(Part::Up),
            _ => None,
        })
        .collect()
    }
    let (mut at, mut rest) = (PathBuf::from("/"), parts(path));
    let mut seen: HashMap<PathBuf, Option<PathBuf>> = HashMap::new();
    let mut round = false;
    while let Some(part) = rest.pop() {
        let name = match part {
            Part::Name(name) => name,
            Part::Up => {
                at.pop();
                continue;
            }
            Part::Followed(link) => {
                seen.insert(link, Some(at.clone()));
                continue;
            }
        };
        let here = at.join(name);
        if round || !std::fs::symlink_metadata(&here).is_ok_and(|m| m.is_symlink()) {
            at = here;
            continue;
        }
        match seen.get(&here) {
            Some(Some(there)) => at = there.clone(),
            Some(None) => {
                round = true;
                at = here;
            }
            None => {
                let target = std::fs::read_link(&here)?;
                if target.is_absolute() {
                    at = PathBuf::from("/");
                }
                seen.insert(here.clone(), None);
                rest.push(Part::Followed(here));
                rest.extend(parts(&target));
            }
        }
    }
    Ok(at)
}

// Returns: ``path``, an absolute one, with every link in it followed (os.path.realpath).
// Errors: ValueError for one with a NUL in it; OSError when a link goes away while it is read.
#[pyfunction]
fn realpath(path: OsString) -> PyResult<OsString> {
    if path.as_encoded_bytes().contains(&0) {
        return Err(PyValueError::new_err(
            "lstat: embedded null character in path",
        ));
    }
    Ok(followed(Path::new(&path))?.into_os_string())
}

// What harness/paths.py calls.
#[pymodule(name = "paths")]
pub mod part {
    #[pymodule_export]
    use super::{Folders, realpath};
}
