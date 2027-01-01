// harness/platform/shared/native/src/record/run_dirs.rs
// Purpose: Finds the run folders under a list of run roots (a live root and its archive), and one run by its id.
// Used by: lib.rs (harness/record/run_dirs.py), ui/conversation_list.rs.

use std::cmp::Reverse;
use std::ffi::{OsStr, OsString};
use std::fs::DirEntry;
use std::path::PathBuf;
use std::time::SystemTime;

use indexmap::IndexMap;
use pyo3::prelude::*;

use crate::files::named;
use crate::py::Text;

// A root's name ("live", "archive") and its folder, or a run's.
type Place = (Text, PathBuf);

// Returns: When the audit log of ``entry`` of a root was last written; None for what is no run's folder. (A linked folder
//   is not one Haskap made: it could lead anywhere the person can read.)
fn logged(entry: &DirEntry) -> Option<SystemTime> {
    if !entry.file_type().ok()?.is_dir() {
        return None;
    }
    let log = std::fs::metadata(entry.path().join("audit.jsonl")).ok()?;
    log.is_file().then(|| log.modified().ok()).flatten()
}

// Returns: The runs under ``roots`` that ``wanted`` takes by name, the one written to last first. A run that is both live
//   and archived is the live one: that is the one still being written to.
fn runs(roots: Vec<Place>, wanted: impl Fn(&OsStr) -> bool) -> Vec<Place> {
    let mut seen: IndexMap<OsString, (SystemTime, Place)> = IndexMap::new();
    for (source, root) in roots {
        let Ok(entries) = std::fs::read_dir(&root) else {
            continue;
        };
        let entries = entries.flatten().filter(|e| wanted(&e.file_name()));
        let mut found: Vec<(OsString, SystemTime)> = entries
            .filter_map(|e| Some((e.file_name(), logged(&e)?)))
            .collect();
        found.sort();
        for (name, when) in found {
            if source.is("live") || !seen.contains_key(&name) {
                let place = (source.clone(), root.join(&name));
                seen.insert(name, (when, place));
            }
        }
    }
    let mut all: Vec<_> = seen.into_values().collect();
    all.sort_by_key(|(when, _)| Reverse(*when));
    all.into_iter().map(|(_, place)| place).collect()
}

// Returns: The runs under ``roots``, the one written to last first.
pub fn all(roots: Vec<Place>) -> Vec<Place> {
    runs(roots, |_| true)
}

#[pymodule(name = "run_dirs")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn run_dirs(py: Python<'_>, roots: Vec<Place>) -> Vec<Place> {
        py.detach(|| all(roots))
    }

    #[pyfunction]
    fn find_run(py: Python<'_>, roots: Vec<Place>, run_id: Text) -> Option<Place> {
        py.detach(|| runs(roots, |name| named(name) == run_id))
            .pop()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    // Makes run ``name`` in ``root``, its log written ``at`` seconds after 1970.
    fn run(root: &Path, name: &str, at: u64) {
        let folder = root.join(name);
        std::fs::create_dir_all(&folder).unwrap();
        let log = std::fs::File::create(folder.join("audit.jsonl")).unwrap();
        let when = SystemTime::UNIX_EPOCH + std::time::Duration::from_secs(at);
        log.set_modified(when).unwrap();
    }

    #[test]
    fn the_live_run_wins_and_the_last_written_comes_first() {
        let top = std::env::temp_dir().join(format!("haskap-run-dirs-{}", std::process::id()));
        let (old, live) = (top.join("old"), top.join("live"));
        run(&old, "run-a", 30);
        run(&old, "run-b", 10);
        run(&live, "run-a", 5);
        std::fs::create_dir_all(live.join("run-empty")).unwrap();
        let roots = vec![
            ("archive".into(), old),
            ("live".into(), live),
            ("x".into(), top.join("none")),
        ];
        let found = runs(roots, |_| true);
        let shown = |(source, path): &Place| {
            let name = path.file_name().unwrap().to_str().unwrap();
            format!("{} {name}", source.sound())
        };
        let found: Vec<String> = found.iter().map(shown).collect();
        std::fs::remove_dir_all(&top).unwrap();
        assert_eq!(found, ["archive run-b", "live run-a"]);
    }
}
