// harness/platform/shared/native/src/paths.rs
// Purpose: Haskap's folders as harness/paths.py worked them out, given again while nothing they follow from
//   has changed; where a path really leads, its links followed; and when a folder was made.
// Used by: harness/paths.py, harness/entries/project_names.py, disk.rs.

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

// What the folders followed from at one moment: the environment variables' values as os.environ holds them
// (each the very object: one set anew is another, even to the same text) and the program.
#[pyclass(frozen)]
struct Stand {
    env: Vec<Option<Py<PyAny>>>,
    program: Program,
}

impl Stand {
    // Returns: Whether nothing was set between this moment and ``other``.
    fn is(&self, other: &Stand) -> bool {
        let same = |pair: (&Option<Py<PyAny>>, &Option<Py<PyAny>>)| match pair {
            (None, None) => true,
            (Some(a), Some(b)) => a.is(b),
            _ => false,
        };
        self.env.len() == other.env.len()
            && self.env.iter().zip(&other.env).all(same)
            && self.program.is(&other.program)
    }
}

#[derive(Default)]
struct Held {
    at: Option<Py<Stand>>,
    folders: HashMap<String, Py<PyAny>>,
}

// Folders by name, each kept while the environment variables ``names`` (as os.environ's table has them)
// and the program stay what they were when it was worked out.
#[pyclass(frozen)]
struct Folders {
    names: Vec<Py<PyAny>>,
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

// Returns: The table os.environ reads its values from; None when something else stands in for os.environ.
//   (The process's own environment is not asked: Python sets that first and its table a moment later, so
//   another thread would see a change here that harness/paths.py does not see yet.)
fn environment(py: Python<'_>) -> PyResult<Option<Bound<'_, PyDict>>> {
    let environ = py
        .import(intern!(py, "os"))?
        .getattr(intern!(py, "environ"))?;
    let table = environ.getattr_opt(intern!(py, "_data"))?;
    Ok(table.and_then(|t| t.cast_into().ok()))
}

#[pymethods]
impl Folders {
    #[new]
    fn new(py: Python<'_>, names: Vec<Bound<'_, PyAny>>) -> PyResult<Self> {
        let environ = py.import("os")?.getattr("environ")?;
        let key = |name| Ok(environ.call_method1("encodekey", (name,))?.unbind());
        Ok(Folders {
            names: names.into_iter().map(key).collect::<PyResult<_>>()?,
            held: Mutex::default(),
        })
    }

    // Returns: What the folders follow from now; None when that cannot be told (os.environ replaced).
    fn now(&self, py: Python<'_>) -> PyResult<Option<Stand>> {
        let Some(table) = environment(py)? else {
            return Ok(None);
        };
        let value = |name: &Py<PyAny>| Ok(table.get_item(name)?.map(Bound::unbind));
        Ok(Some(Stand {
            env: self.names.iter().map(value).collect::<PyResult<_>>()?,
            program: Program::now(py)?,
        }))
    }

    // Returns: The folder kept as ``name``, or None when it is to be worked out (again).
    fn get(&self, py: Python<'_>, name: &str) -> PyResult<Option<Py<PyAny>>> {
        if tested(py)? {
            return Ok(None);
        }
        let Some(now) = self.now(py)? else {
            return Ok(None);
        };
        let held = self.held.lock_py_attached(py);
        let held = held.unwrap_or_else(|e| e.into_inner());
        let same = held.at.as_ref().is_some_and(|at| at.get().is(&now));
        let folder = held.folders.get(name).filter(|_| same);
        Ok(folder.map(|f| f.clone_ref(py)))
    }

    // Keeps ``folder`` as ``name``, unless the environment or the program changed since ``began``, when the
    // working out of it began (now()): another thread may have changed them in the middle of it. Drops what
    // was kept under another environment or program.
    fn keep(
        &self,
        py: Python<'_>,
        name: String,
        folder: Py<PyAny>,
        began: Py<Stand>,
    ) -> PyResult<()> {
        if !self.now(py)?.is_some_and(|now| now.is(began.get())) {
            return Ok(());
        }
        let held = self.held.lock_py_attached(py);
        let mut held = held.unwrap_or_else(|e| e.into_inner());
        let mut before = None;
        if !held.at.as_ref().is_some_and(|at| at.get().is(began.get())) {
            let fresh = Held {
                at: Some(began),
                folders: HashMap::new(),
            };
            before = Some(std::mem::replace(&mut *held, fresh));
        }
        let other = held.folders.insert(name, folder);
        drop(held); // what is let go of is Python's, and goes once nothing is held
        drop((before, other));
        Ok(())
    }
}

// Returns: ``path`` (an absolute one) with every link in it followed, as os.path.realpath gives it. What
//   does not exist stays as it is named, and so does all that follows a link that leads round to itself.
pub fn followed(path: &Path) -> std::io::Result<PathBuf> {
    followed_by(path, |here| {
        if std::fs::symlink_metadata(here).is_ok_and(|m| m.is_symlink()) {
            return std::fs::read_link(here).map(Some);
        }
        Ok(None)
    })
}

// Returns: As followed, by ``link``: what the link at a path (the folders on the way to it no links) names, None where
//   there is none.
pub fn followed_by(
    path: &Path,
    mut link: impl FnMut(&Path) -> std::io::Result<Option<PathBuf>>,
) -> std::io::Result<PathBuf> {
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
        let target = if round { None } else { link(&here)? };
        let Some(target) = target else {
            at = here;
            continue;
        };
        match seen.get(&here) {
            Some(Some(there)) => at = there.clone(),
            Some(None) => {
                round = true;
                at = here;
            }
            None => {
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

// Returns: When ``path`` was made, in nanoseconds since 1970 (os.stat's st_birthtime_ns, which Python has on no Linux yet),
//   None where that is not told.
#[pyfunction]
fn born(path: PathBuf) -> Option<i64> {
    let at = std::fs::metadata(path).ok()?.created().ok()?;
    let since = at.duration_since(std::time::UNIX_EPOCH).ok()?;
    i64::try_from(since.as_nanos()).ok().filter(|ns| *ns > 0)
}

// What harness/paths.py and harness/entries/project_names.py call.
#[pymodule(name = "paths")]
pub mod part {
    #[pymodule_export]
    use super::{Folders, born, realpath};
}
