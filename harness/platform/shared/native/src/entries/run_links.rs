// harness/platform/shared/native/src/entries/run_links.rs
// Purpose: The links a sandboxed program leaves in its run's own folders, where Haskap and the adapters write and read by
//   name: those that lead to anything the program could not reach itself are taken away before they are followed, and so
//   are pipes, which would hold whoever opens them.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/run_links.py.

use std::collections::HashMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use pyo3::prelude::*;

use crate::disk::{real, refused_at};

// The links in a folder at one moment: {link: what it says it leads to}.
#[pyclass(frozen)]
pub struct Links(HashMap<PathBuf, PathBuf>);

// Returns: Whether folder ``folder`` keeps its own owner from its list or, as one with mode 0600, from all that is in it.
#[cfg(unix)]
fn is_closed(folder: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    fs::symlink_metadata(folder).is_ok_and(|is| is.permissions().mode() & 0o500 != 0o500)
}

#[cfg(not(unix))]
fn is_closed(_folder: &Path) -> bool {
    false
}

#[cfg(unix)]
fn opened_up(folder: &Path) -> io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(folder, fs::Permissions::from_mode(0o700))
}

#[cfg(not(unix))]
fn opened_up(_folder: &Path) -> io::Result<()> {
    Ok(())
}

#[cfg(unix)]
fn is_pipe(is: fs::FileType) -> bool {
    std::os::unix::fs::FileTypeExt::is_fifo(&is)
}

#[cfg(not(unix))]
fn is_pipe(_is: fs::FileType) -> bool {
    false
}

// Returns: Whether ``error`` says that nothing can be opened at the path it is of: it is gone, or longer than any path.
fn is_nowhere(error: &io::Error) -> bool {
    error.kind() == io::ErrorKind::NotFound || {
        #[cfg(unix)]
        let long = error.raw_os_error() == Some(libc::ENAMETOOLONG);
        #[cfg(not(unix))]
        let long = false;
        long
    }
}

// Tells ``each`` every link and pipe in the tree at ``top`` (whether it is a link, its path); no link is followed.
// A folder its program closed is opened first: Haskap could still be led through a link in it by name.
// Errors: OSError for a folder that cannot be looked at.
fn walk(top: &Path, each: &mut impl FnMut(bool, &Path) -> PyResult<()>) -> PyResult<()> {
    let mut waiting = vec![top.to_path_buf()];
    while let Some(folder) = waiting.pop() {
        if is_closed(&folder) {
            opened_up(&folder).map_err(|e| refused_at(&e, &folder))?;
        }
        let listed = match fs::read_dir(&folder) {
            Err(e) if is_nowhere(&e) => continue,
            listed => listed.map_err(|e| refused_at(&e, &folder))?,
        };
        for one in listed {
            let one = one.map_err(|e| refused_at(&e, &folder))?;
            let path = one.path();
            let is = match one.file_type() {
                Err(e) if is_nowhere(&e) => continue,
                is => is.map_err(|e| refused_at(&e, &path))?,
            };
            if is.is_symlink() || is_pipe(is) {
                each(is.is_symlink(), &path)?;
            } else if is.is_dir() {
                waiting.push(path);
            }
        }
    }
    Ok(())
}

// Returns: Whether ``path`` is a file of the system's own, or a folder of its programs, that anyone may read and only the
//   system may write (the /usr/bin/python3 of an environment its program made).
#[cfg(unix)]
fn is_systems(path: &Path) -> bool {
    use std::os::unix::fs::MetadataExt;
    let apart = ["/proc", "/dev", "/sys"];
    let owner = fs::metadata("/usr").ok().map(|is| is.uid());
    !apart.iter().any(|p| path.starts_with(p))
        && fs::symlink_metadata(path).is_ok_and(|is| {
            (is.is_file() || is.is_dir() && path.starts_with("/usr"))
                && Some(is.uid()) == owner
                && is.mode() & 0o026 == 0o004
        })
}

#[cfg(not(unix))]
fn is_systems(_path: &Path) -> bool {
    false
}

// Removes the link or pipe at ``path``, also from a folder that lets nothing in it be removed.
fn remove(path: &Path) -> PyResult<()> {
    let gone = || {
        let gone = fs::remove_file(path);
        // (A link to a folder is one, to Windows.)
        #[cfg(not(unix))]
        let gone = gone.or_else(|_| fs::remove_dir(path));
        gone
    };
    let gone = gone().or_else(|e| match path.parent() {
        Some(folder) if e.kind() == io::ErrorKind::PermissionDenied => {
            opened_up(folder).and_then(|()| gone())
        }
        _ => Err(e),
    });
    gone.map_err(|e| refused_at(&e, path))
}

// Returns: The links in folder ``top`` now. Errors: OSError.
#[pyfunction]
fn now(py: Python<'_>, top: PathBuf) -> PyResult<Links> {
    let mut links = HashMap::new();
    py.detach(|| {
        walk(&top, &mut |is_link, path| {
            if is_link {
                let to = fs::read_link(path).map_err(|e| refused_at(&e, path))?;
                links.insert(path.to_path_buf(), to);
            }
            Ok(())
        })
    })?;
    Ok(Links(links))
}

fn is_within(path: &Path, places: &[PathBuf]) -> bool {
    real(path).is_ok_and(|to| places.iter().any(|p| to.starts_with(p)))
}

fn all_real(places: &[PathBuf]) -> Vec<PathBuf> {
    places.iter().filter_map(|p| real(p).ok()).collect()
}

// Takes from folders ``tops`` every pipe, and every link that leads anywhere but into one of ``places``; those of ``known``
//   stay while they say what they said.
// Returns: What was taken away, each with where it said it led (None: a pipe).
// Errors: OSError when something could not be: nothing may be followed there then.
#[pyfunction]
#[pyo3(signature = (tops, places, known=None))]
fn cut(
    py: Python<'_>,
    tops: Vec<PathBuf>,
    places: Vec<PathBuf>,
    known: Option<&Links>,
) -> PyResult<Vec<(PathBuf, Option<PathBuf>)>> {
    py.detach(|| {
        let places = all_real(&places);
        let mut out = Vec::new();
        for top in &tops {
            walk(top, &mut |is_link, path| {
                let mut said = None;
                if is_link {
                    let to = fs::read_link(path).map_err(|e| refused_at(&e, path))?;
                    if known.and_then(|k| k.0.get(path)) == Some(&to) || is_within(path, &places) {
                        return Ok(());
                    }
                    said = Some(to);
                }
                remove(path)?;
                out.push((path.to_path_buf(), said));
                Ok(())
            })?;
        }
        Ok(out)
    })
}

// Returns: Those of links ``links`` that lead neither into one of ``places`` nor to the system's own.
#[pyfunction]
fn astray(py: Python<'_>, links: Vec<PathBuf>, places: Vec<PathBuf>) -> Vec<PathBuf> {
    py.detach(|| {
        let places = all_real(&places);
        let mut links = links;
        links.retain(|at| !is_within(at, &places) && !real(at).is_ok_and(|to| is_systems(&to)));
        links
    })
}

// What harness/entries/run_links.py calls.
#[pymodule(name = "run_links")]
pub mod part {
    #[pymodule_export]
    use super::{Links, astray, cut, now};
}
