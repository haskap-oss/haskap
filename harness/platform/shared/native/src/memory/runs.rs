// harness/platform/shared/native/src/memory/runs.rs
// Purpose: Which finished runs' records memory has not read yet, and the projects that conversations with Haskap
//   were started on. Asked on every message to Haskap: a file that did not change is not read again.
// Used by: harness/memory/__init__.py.

use std::collections::HashMap;
use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use pyo3::prelude::*;
use serde::Deserialize;
use serde_json::Value;

use crate::context::project_sources::{Sig, object};
use crate::py;

// The largest record read.
const MOST: u64 = 8 * 262_144;

// What is kept of a file while it does not change.
struct Kept<T>(HashMap<PathBuf, (Sig, T)>);

impl<T: Clone> Kept<T> {
    // Returns: What ``read`` makes of the file at ``path``, read again only once it changed. Errors: ``read``'s.
    fn of(&mut self, path: &Path, read: impl FnOnce(&Path) -> PyResult<T>) -> PyResult<T> {
        let (now, _) = Sig::of(path);
        if let Some((was, kept)) = self.0.get(path)
            && *was == now
        {
            return Ok(kept.clone());
        }
        let made = read(path)?;
        self.0.insert(path.into(), (now, made.clone()));
        Ok(made)
    }
}

// Returns: The JSON object at ``path``, an empty one when it is missing, too large, a link or no object.
fn record(path: &Path) -> PyResult<serde_json::Map<String, Value>> {
    let plain = fs::symlink_metadata(path).is_ok_and(|m| m.is_file() && m.len() <= MOST);
    let raw = if plain { fs::read(path).ok() } else { None };
    let raw = raw.filter(|raw| std::str::from_utf8(raw).is_ok());
    Ok(raw
        .map(|raw| object(&raw))
        .transpose()?
        .flatten()
        .unwrap_or_default())
}

// A run whose records may be read: its folder's name, the mark they are read at (its status file's time and size)
// and the repository it worked on, as its record names it.
type Unread = (OsString, String, String);

// The runs of a folder.
#[pyclass]
struct Runs(Mutex<(Kept<bool>, Kept<String>)>);

// Returns: The runs in ``root`` that ended and whose mark is not the one in ``seen``, by name; None when ``root``
//   cannot be read.
fn unread(
    root: &Path,
    seen: &HashMap<OsString, String>,
    (ended, repos): &mut (Kept<bool>, Kept<String>),
) -> PyResult<Option<Vec<Unread>>> {
    let Ok(all) = fs::read_dir(root) else {
        return Ok(None);
    };
    let mut names = vec![];
    for entry in all {
        let Ok(entry) = entry else { return Ok(None) };
        let name = entry.file_name();
        if !name.as_encoded_bytes().starts_with(b".") && entry.path().is_dir() {
            names.push(name);
        }
    }
    names.sort();
    // (Runs that are gone are not kept for ever.)
    if ended.0.len() > 2 * names.len() + 100 {
        ended.0.clear();
        repos.0.clear();
    }
    let mut out = vec![];
    for name in names {
        let host = root.join(&name).join("host");
        let status = host.join("status.json");
        let (Sig(Some((_, size, at))), true) = Sig::of(&status) else {
            continue;
        };
        let mark = format!("{at}:{size}");
        if seen.get(&name) == Some(&mark) || host.join("live.json").exists() {
            continue;
        }
        let done = ended.of(&status, |path| {
            let record = record(path)?;
            Ok(match record.get("status") {
                None | Some(Value::Null) => false,
                Some(Value::String(status)) => !matches!(status.as_str(), "" | "running"),
                Some(_) => true,
            })
        })?;
        if !done {
            continue;
        }
        let repo = repos.of(&host.join("run.json"), |path| {
            let record = record(path)?;
            let repo = record.get("repo");
            if py::truthy(repo) {
                py::string(repo)
            } else {
                Ok(String::new())
            }
        })?;
        out.push((name, mark, repo));
    }
    Ok(Some(out))
}

#[pymethods]
impl Runs {
    #[new]
    fn new() -> Runs {
        Runs(Mutex::new((Kept(HashMap::new()), Kept(HashMap::new()))))
    }

    fn unread(
        &self,
        py: Python<'_>,
        root: PathBuf,
        seen: HashMap<OsString, String>,
    ) -> PyResult<Option<Vec<Unread>>> {
        py.detach(|| {
            let mut kept = self.0.lock().unwrap_or_else(|e| e.into_inner());
            unread(&root, &seen, &mut kept)
        })
    }
}

// What a conversation's file says of its project and when it was last used.
#[derive(Clone, Default, Deserialize)]
struct Head {
    #[serde(default)]
    project: Value,
    #[serde(default)]
    updated: Value,
    #[serde(default)]
    created: Value,
}

fn head(path: &Path) -> PyResult<Head> {
    let Ok(raw) = fs::read(path) else {
        return Ok(Head::default());
    };
    // (A conversation can be long: only these three are kept of it.)
    let text = std::str::from_utf8(&raw).unwrap_or_default();
    // (A list of the three would be read as them too: only an object is a conversation.)
    let is_object = text.trim_ascii_start().starts_with('{');
    let sound = is_object && !text.contains("$serde_json::private");
    if sound && let Ok(head) = serde_json::from_str(text) {
        return Ok(head);
    }
    if text.is_empty() {
        return Ok(Head::default());
    }
    let mut record = object(text.as_bytes())?.unwrap_or_default();
    let mut take = |name| record.remove(name).unwrap_or_default();
    Ok(Head {
        project: take("project"),
        updated: take("updated"),
        created: take("created"),
    })
}

// The conversations of a folder.
#[pyclass]
struct Conversations(Mutex<Kept<Head>>);

type Used<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>, Bound<'py, PyAny>);

#[pymethods]
impl Conversations {
    #[new]
    fn new() -> Conversations {
        Conversations(Mutex::new(Kept(HashMap::new())))
    }

    // Returns: (path, name, when last used) of the project of each conversation in ``folder`` that has one, as its
    //   file says them.
    fn projects<'py>(&self, py: Python<'py>, folder: PathBuf) -> PyResult<Vec<Used<'py>>> {
        let heads = py.detach(|| -> PyResult<Vec<Head>> {
            let mut kept = self.0.lock().unwrap_or_else(|e| e.into_inner());
            let all = fs::read_dir(&folder).into_iter().flatten().flatten();
            let paths = all.map(|e| e.path()).filter(|p| {
                let name = p.file_name().unwrap_or_default().as_encoded_bytes();
                name.starts_with(b"planner-") && name.ends_with(b".json")
            });
            let paths: Vec<PathBuf> = paths.collect();
            kept.0.retain(|path, _| paths.contains(path));
            paths.iter().map(|path| kept.of(path, head)).collect()
        })?;
        let mut out = vec![];
        for head in heads {
            let Value::Object(project) = &head.project else {
                continue;
            };
            let path = project.get("path");
            if !py::truthy(path) {
                continue;
            }
            let told = |v: Option<&Value>| py::object(py, v.unwrap_or(&Value::Null));
            let used = Some(&head.updated).filter(|u| py::truthy(Some(u)));
            out.push((
                told(path)?,
                told(project.get("name"))?,
                told(used.or(Some(&head.created)))?,
            ));
        }
        Ok(out)
    }
}

// What harness/memory/__init__.py calls.
#[pymodule(name = "memory_runs")]
pub mod part {
    #[pymodule_export]
    use super::{Conversations, Runs};
}
