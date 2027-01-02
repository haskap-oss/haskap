// harness/platform/shared/native/src/runtime/own_data.rs
// Purpose: Where many paths lead and what is there, looked at together: a list of paths lets the rest of Haskap go on
//   once, however many they are.
// Used by: lib.rs (harness/runtime/own_data.py, harness/runtime/storage.py, harness/paths.py).

use std::ffi::OsString;
use std::path::{Path, PathBuf};

use pyo3::prelude::*;

// The paths of a list, None for one that no file can have.
fn taken(paths: Vec<Bound<'_, PyAny>>) -> Vec<Option<PathBuf>> {
    let path = |given: Bound<'_, PyAny>| given.extract::<PathBuf>().ok();
    let named = |path: &PathBuf| !path.as_os_str().as_encoded_bytes().contains(&0);
    let paths = paths.into_iter();
    paths.map(|given| path(given).filter(named)).collect()
}

// Returns: The nearest folder holding ``marker`` of ``real`` and those above it, but for the topmost one.
fn marked<'a>(real: &'a Path, marker: &Path) -> Option<&'a Path> {
    let holds = |at: &&Path| at.join(marker).symlink_metadata().is_ok();
    real.ancestors()
        .filter(|at| at.parent().is_some())
        .find(holds)
}

// Returns: Whether ``error`` says that nothing is there, as pathlib's exists() takes it.
fn says_none(error: &std::io::Error) -> bool {
    #[cfg(unix)]
    let none = [libc::ENOENT, libc::ENOTDIR, libc::EBADF, libc::ELOOP];
    // (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND, ERROR_NOT_READY, ERROR_INVALID_NAME, ERROR_CANT_RESOLVE_FILENAME)
    #[cfg(not(unix))]
    let none = [2, 3, 21, 123, 1921];
    error
        .raw_os_error()
        .is_some_and(|code| none.contains(&code))
}

// What harness/runtime/own_data.py, harness/runtime/storage.py and harness/paths.py call.
#[pymodule(name = "own_data")]
pub mod part {
    use super::*;

    // Returns: For each of ``paths`` (absolute ones) where it leads, its links followed (os.path.realpath), and the
    //   nearest folder above there that holds ``marker``, "" where none does; what leads into one of ``ours`` (places
    //   with their links followed) is not looked at for that. None for one that cannot be followed.
    #[pyfunction]
    fn led(
        py: Python<'_>,
        paths: Vec<Bound<'_, PyAny>>,
        ours: Vec<PathBuf>,
        marker: PathBuf,
    ) -> Vec<Option<(OsString, OsString)>> {
        let paths = taken(paths);
        let led = |path: Option<PathBuf>| {
            let real = crate::disk::real(&path?).ok()?;
            let is_ours = ours.iter().any(|place| real.starts_with(place));
            let folder = if is_ours {
                None
            } else {
                marked(&real, &marker)
            };
            let folder = folder.map(|at| at.as_os_str().to_owned());
            Some((real.into_os_string(), folder.unwrap_or_default()))
        };
        py.detach(|| paths.into_iter().map(led).collect())
    }

    // Returns: Whether something is at each of ``paths`` (a link itself, unless ``followed``); None where that cannot
    //   be told.
    #[pyfunction]
    fn there(py: Python<'_>, paths: Vec<Bound<'_, PyAny>>, followed: bool) -> Vec<Option<bool>> {
        let paths = taken(paths);
        let there = |path: Option<PathBuf>| {
            let Some(path) = path else {
                return Some(false);
            };
            let found = if followed {
                path.metadata()
            } else {
                path.symlink_metadata()
            };
            match found {
                Ok(_) => Some(true),
                Err(e) => says_none(&e).then_some(false),
            }
        };
        py.detach(|| paths.into_iter().map(there).collect())
    }
}
