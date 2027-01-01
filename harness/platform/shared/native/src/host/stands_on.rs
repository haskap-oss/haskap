// harness/platform/shared/native/src/host/stands_on.rs
// Purpose: Whether an answer read from files and from Git may be given again: how each file it stands on looks (nothing is
//   read), and which files say where a branch of a repository stands and where the repository came from. So an answer a
//   page asks for every few seconds starts Git only once one of them is another.
// Used by: lib.rs (harness/host/publish.py: view).

use std::fs::Metadata;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use pyo3::prelude::*;
use pyo3::types::PyBytes;

// What in a repository's own config makes it stand on more than is looked at here: files it takes in, a config of one
// working tree, branches kept in another form.
const MORE: [&[u8]; 3] = [b"include", b"worktreeconfig", b"refstorage"];

// Adds to ``out`` what tells the file that ``about`` is of from another, or from itself once it was written.
// Returns: The latest time it says.
fn look(about: &Metadata, out: &mut Vec<u8>) -> i64 {
    let since = |t: std::io::Result<std::time::SystemTime>| {
        let t = t.ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok());
        t.map_or(0, |t| t.as_nanos() as i64)
    };
    #[cfg(unix)]
    let (more, changed) = {
        use std::os::unix::fs::MetadataExt;
        let changed = about.ctime().saturating_mul(1_000_000_000);
        let more = [about.dev(), about.ino(), u64::from(about.mode())];
        (more, changed.saturating_add(about.ctime_nsec()))
    };
    #[cfg(not(unix))]
    let (more, changed) = {
        let kind = u64::from(about.is_dir()) + 2 * u64::from(about.is_symlink());
        ([kind, 0, 0], since(about.created()))
    };
    let written = since(about.modified());
    for n in [more[0], more[1], more[2], about.len()] {
        out.extend(n.to_le_bytes());
    }
    for n in [written, changed] {
        out.extend(n.to_le_bytes());
    }
    written.max(changed)
}

// Returns: The text of small file ``path``, without the spaces around it.
fn said(path: &Path) -> Option<Vec<u8>> {
    let data = crate::files::bytes(path).ok()?;
    Some(data.trim_ascii().to_vec())
}

// Returns: The path that ``text`` names in folder ``at``.
fn named(at: &Path, text: &[u8]) -> PathBuf {
    at.join(crate::disk::path_of(text))
}

// Returns: The files that say where ``reference`` of the repository in ``repo`` stands, whether ``commit`` is in it and where
//   it came from ("origin"); None for one that stands on more than these (MORE; a branch that names another, objects that
//   are somebody else's, a folder inside a repository).
fn files_of(repo: &Path, reference: &str, commit: &str) -> Option<Vec<PathBuf>> {
    let dot = repo.join(".git");
    let mut out = vec![repo.to_owned(), dot.clone()];
    if !repo.exists() {
        return Some(out);
    }
    let own = if dot.is_dir() {
        dot
    } else if dot.is_file() {
        // (A working tree beside the repository's first one.)
        named(repo, said(&dot)?.strip_prefix(b"gitdir:")?.trim_ascii())
    } else {
        repo.to_owned()
    };
    let shared = own.join("commondir");
    let common = match said(&shared) {
        Some(at) => named(&own, &at),
        None => own.clone(),
    };
    // (In what is no whole repository Git looks for one in the folders above.)
    if !own.join("HEAD").is_file() || !common.join("objects").is_dir() {
        return None;
    }
    let config = common.join("config");
    let has = crate::files::bytes(&config).ok()?.to_ascii_lowercase();
    if MORE.iter().any(|m| has.windows(m.len()).any(|w| w == *m)) {
        return None;
    }
    let branch = common.join(reference);
    let elsewhere = common.join("objects/info/alternates");
    let is_link = branch.symlink_metadata().is_ok_and(|m| m.is_symlink());
    if is_link || elsewhere.exists() || said(&branch).is_some_and(|s| s.starts_with(b"ref:")) {
        return None;
    }
    out.extend([own.join("HEAD"), shared, config, branch, elsewhere]);
    let rest = [
        "packed-refs",
        "reftable",
        "remotes/origin",
        "branches/origin",
        "objects",
        "objects/pack",
    ];
    out.extend(rest.map(|name| common.join(name)));
    if let Some((folder, file)) = commit.split_at_checked(2) {
        out.push(common.join("objects").join(folder).join(file));
    }
    Some(out)
}

#[pymodule(name = "stands_on")]
pub mod part {
    use super::*;

    // Returns: (how files ``paths`` look now: the same only while none was written, replaced, made or removed; the latest
    //   time one of them was, in nanoseconds). A link counts with what it leads to.
    #[pyfunction]
    fn looks(py: Python<'_>, paths: Vec<PathBuf>) -> (Bound<'_, PyBytes>, i64) {
        let (out, newest) = py.detach(|| {
            let (mut out, mut newest) = (Vec::with_capacity(paths.len() * 50), 0);
            for path in &paths {
                let about = path.symlink_metadata().ok();
                let leads = about.as_ref().filter(|a| a.is_symlink());
                let to = leads.and_then(|_| path.metadata().ok());
                for about in [about, to] {
                    out.push(u8::from(about.is_some()));
                    if let Some(about) = about {
                        newest = newest.max(look(&about, &mut out));
                    }
                }
            }
            (out, newest)
        });
        (PyBytes::new(py, &out), newest)
    }

    // Returns: files_of's.
    #[pyfunction]
    fn repository(
        py: Python<'_>,
        repo: PathBuf,
        reference: &str,
        commit: &str,
    ) -> Option<Vec<PathBuf>> {
        py.detach(|| files_of(&repo, reference, commit))
    }
}
