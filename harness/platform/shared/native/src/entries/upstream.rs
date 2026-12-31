// harness/platform/shared/native/src/entries/upstream.rs
// Purpose: The hash a pinned source is known by, of its whole folder: every file and link in it, read on several
//   cores. A skill pack's source is hashed at each of its launches, some of them more than ten thousand files.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/upstream.py.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::disk::{bytes_of, python_name, refused_at};
use crate::hash;
use crate::py::{Text, joined};

// One row of the hash: the path below the folder, what is there ("file", "exec", "link"), its sha256.
struct Row {
    path: Vec<u8>,
    is: Text,
    sha256: String,
}

// A file whose content is still to be read.
struct File {
    row: usize,
    at: PathBuf,
}

#[derive(Default)]
struct Found {
    rows: Vec<Row>,
    files: Vec<File>,
}

#[cfg(unix)]
fn is_run(about: &fs::Metadata) -> bool {
    use std::os::unix::fs::PermissionsExt;
    about.permissions().mode() & 0o111 != 0
}

#[cfg(not(unix))]
fn is_run(_: &fs::Metadata) -> bool {
    false
}

// Returns: Where the link at ``path`` leads, as its bytes.
fn target(path: &Path) -> PyResult<Vec<u8>> {
    #[cfg(unix)]
    {
        fs::read_link(path)
            .map(|to| bytes_of(to.as_os_str()))
            .map_err(|e| refused_at(&e, path))
    }
    // (Python gives such a link's target in a form of its own there.)
    #[cfg(not(unix))]
    Python::attach(|py| {
        let os = py.import("os")?;
        let to = os.call_method1("readlink", (path,))?;
        os.call_method1("fsencode", (to,))?.extract()
    })
}

impl Found {
    // Adds what is in folder ``at``, whose path below the top is ``below`` (with its last "/"), but for the names in
    //   ``not``, and then what is in its folders. A folder that cannot be listed is as an empty one. Errors: OSError;
    //   ValueError for what is no file, link or folder.
    fn walk(
        &mut self,
        at: &Path,
        below: &[u8],
        not: &[String],
        kinds: Option<&HashMap<Text, Text>>,
    ) -> PyResult<()> {
        let mut left = vec![(at.to_path_buf(), below.to_vec())];
        while let Some((at, below)) = left.pop() {
            // (Python's walk leaves out a folder whose listing breaks off, too.)
            let Ok(Ok(listed)) = fs::read_dir(&at).map(|all| all.collect::<Result<Vec<_>, _>>())
            else {
                continue;
            };
            let (mut folders, mut links, mut others) = (vec![], vec![], vec![]);
            for one in listed {
                let link = one.file_type().is_ok_and(|t| t.is_symlink());
                let folder = if link {
                    fs::metadata(one.path()).is_ok_and(|m| m.is_dir())
                } else {
                    one.file_type().is_ok_and(|t| t.is_dir())
                };
                match (folder, link) {
                    (true, true) => links.push(one.file_name()),
                    (true, false) => folders.push(one.file_name()),
                    _ => others.push(one.file_name()),
                }
            }
            links.sort();
            for name in others.iter().chain(&links) {
                let path = [&below[..], name.as_encoded_bytes()].concat();
                if not.iter().any(|n| n.as_bytes() == path) {
                    continue;
                }
                self.add(at.join(name), path, kinds)?;
            }
            folders.sort_by(|a, b| b.cmp(a));
            for name in folders {
                let path = [&below[..], name.as_encoded_bytes(), b"/"].concat();
                left.push((at.join(name), path));
            }
        }
        Ok(())
    }

    fn add(
        &mut self,
        at: PathBuf,
        path: Vec<u8>,
        kinds: Option<&HashMap<Text, Text>>,
    ) -> PyResult<()> {
        let about = fs::symlink_metadata(&at).map_err(|e| refused_at(&e, &at))?;
        let mut row = Row {
            path,
            is: "link".into(),
            sha256: String::new(),
        };
        if about.is_symlink() {
            row.sha256 = hash::hex(&hash::sha256(&target(&at)?));
        } else if about.is_file() {
            row.is = match kinds {
                None => if is_run(&about) { "exec" } else { "file" }.into(),
                Some(kinds) => {
                    let told = kinds.get(&Text::part(&row.path));
                    told.cloned().unwrap_or_else(|| "file".into())
                }
            };
            self.files.push(File {
                row: self.rows.len(),
                at,
            });
        } else {
            return Err(Python::attach(|py| {
                let why = python_name(py, &bytes_of(at.as_os_str()))
                    .and_then(|at| at.add(": not a regular file or a symlink"));
                why.map_or_else(|e| e, |why| PyValueError::new_err(why.unbind()))
            }));
        }
        self.rows.push(row);
        Ok(())
    }
}

// Returns: What Python's ``text.encode()`` raises for the line of ``row``, whose name is no UTF-8.
fn unsaid(name: &Text, row: &Row) -> PyErr {
    let line = || {
        let line = joined(&[name, &"\0", &row.is, &"\0", &row.sha256, &"\n"]);
        Python::attach(|py| line.into_pyobject(py)?.call_method0("encode").map(drop))
    };
    line()
        .err()
        .unwrap_or_else(|| PyValueError::new_err("a file's name is no UTF-8"))
}

// Returns: The sha256 of the tree below ``root``, but for the files ``not`` at its top. ``kinds``: what each path is
//   that is no plain file, where the system does not say it (Windows). Errors: OSError; ValueError for what is no
//   file, link or folder, and for a name that is no UTF-8.
fn tree(root: &Path, not: &[String], kinds: Option<HashMap<Text, Text>>) -> PyResult<String> {
    let mut found = Found::default();
    let walked = found.walk(root, b"", not, kinds.as_ref());
    let Found { mut rows, files } = found;
    let paths: Vec<&Path> = files.iter().map(|f| &*f.at).collect();
    // (What was met first is what is said: a file that cannot be read before the rest of the folder.)
    for (file, made) in files.iter().zip(hash::of_files(&paths)) {
        rows[file.row].sha256 = made.map_err(|e| refused_at(&e, &file.at))?;
    }
    walked?;
    let mut odd: Vec<(Text, &Row)> = Vec::new();
    for row in &rows {
        if std::str::from_utf8(&row.path).is_err() {
            let name = Python::attach(|py| python_name(py, &row.path)?.extract())?;
            odd.push((name, row));
        }
    }
    if let Some((name, row)) = odd.iter().min_by(|a, b| a.0.cmp(&b.0)) {
        return Err(unsaid(name, row));
    }
    rows.sort_by(|a, b| a.path.cmp(&b.path));
    let mut all = Vec::with_capacity(rows.len() * 128);
    for row in &rows {
        for part in [
            &row.path[..],
            b"\0",
            row.is.as_ref(),
            b"\0",
            row.sha256.as_bytes(),
            b"\n",
        ] {
            all.extend_from_slice(part);
        }
    }
    Ok(hash::hex(&hash::sha256(&all)))
}

#[pymodule(submodule, name = "upstream")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn tree_sha256(
        py: Python<'_>,
        root: PathBuf,
        not: Vec<String>,
        kinds: Option<HashMap<Text, Text>>,
    ) -> PyResult<String> {
        py.detach(|| tree(&root, &not, kinds))
    }
}
