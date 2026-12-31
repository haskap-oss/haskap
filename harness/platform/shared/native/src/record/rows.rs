// harness/platform/shared/native/src/record/rows.rs
// Purpose: The rows of a run's own record (audit.jsonl) that say how the run goes on, without the files and
//   log lines its entries' work gave (adapter_signal), which are most of a long run's record and which
//   its pages do not read. Each line is read once. A row is given as its line, which Python reads
//   (harness/record/jsonl.py), and whatever is out of the ordinary is Python's to read and to refuse:
//   a record that is not there or not a plain file, or that has a line this cannot vouch for.
// Used by: lib.rs (harness/record/jsonl.py: read_steps), ui/run_steps.rs.

use std::fs::{File, OpenOptions};
use std::io::{Error, Result};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};

use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use serde::Deserialize;
use serde_json::Value;

use super::kept::Kept;
use super::tail::{Look, Tail};
use crate::py::{is_space, long_number};

// The rows left out.
const SIGNAL: &str = "adapter_signal";

static READ: Kept<Rows> = Kept::new(256);
static MADE: AtomicU64 = AtomicU64::new(1);

#[derive(Default)]
struct Rows {
    // Which reading of a record this is: another number for one read anew.
    made: u64,
    tail: Tail,
    given: Vec<Box<str>>,
    // A line is Python's to read, so all of the record is.
    odd: bool,
}

#[derive(Deserialize)]
struct Row {
    #[serde(default)]
    event: Value,
}

// Returns: Whether the row that line ``text`` is belongs to the rows given; None where Python has to say
//   what it is.
fn wanted(text: &str) -> Option<bool> {
    if !text.trim_start().starts_with('{') || long_number(text) {
        return None;
    }
    let row: Row = serde_json::from_str(text).ok()?;
    Some(row.event.as_str() != Some(SIGNAL))
}

// Returns: The record at ``path``, open to be read: never through a link, never one that waits.
fn open(path: &Path) -> Result<File> {
    let mut how = OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut how, libc::O_NOFOLLOW | libc::O_NONBLOCK);
    how.open(path)
}

impl Rows {
    // Reads what was added to the record at ``path`` since the last look. Errors: The file's, or one of a
    //   record larger than ``cap``.
    fn look(&mut self, path: &Path, cap: u64) -> Result<()> {
        loop {
            let file = open(path)?;
            let about = file.metadata()?;
            if !about.is_file() || about.len() > cap {
                return Err(Error::other("not a record to read here"));
            }
            let Look::More {
                anew, whole, more, ..
            } = self.tail.read(file)?
            else {
                return Ok(());
            };
            if anew {
                (self.given, self.odd) = (Vec::new(), false);
                self.made = MADE.fetch_add(1, Ordering::Relaxed);
            }
            for line in whole.split('\n').filter(|l| !l.chars().all(is_space)) {
                match wanted(line) {
                    Some(true) => self.given.push(line.into()),
                    Some(false) => {}
                    None => self.odd = true,
                }
            }
            if !more {
                return Ok(());
            }
        }
    }
}

// How far the lines of a record were taken: which reading of it, and how many of its lines.
pub type Taken = (u64, usize);

// Returns: The lines of the record at ``path``, but the signals', in their order: those past ``taken``, where it
//   is still the record that was read then, else all; and how far they go. None where Python has to read
//   it itself.
pub fn past(py: Python<'_>, path: &Path, cap: u64, taken: Taken) -> Option<(Vec<String>, Taken)> {
    let rows = READ.of(py, path);
    let mut rows = rows.lock_py_attached(py).unwrap_or_else(|e| e.into_inner());
    let me: &mut Rows = &mut rows;
    if py.detach(|| me.look(path, cap)).is_err() {
        *me = Rows::default();
        return None;
    }
    let from = if taken.0 == me.made { taken.1 } else { 0 };
    let more = me.given.iter().skip(from).map(ToString::to_string);
    (!me.odd).then(|| (more.collect(), (me.made, me.given.len())))
}

// Returns: The lines of the record at ``path``, but the signals', in their order; None where Python has to read
//   it itself.
pub fn steps(py: Python<'_>, path: &Path, cap: u64) -> Option<Vec<String>> {
    past(py, path, cap, (0, 0)).map(|(lines, _)| lines)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_line_is_left_out_only_where_it_is_surely_a_signal() {
        assert_eq!(wanted(r#"{"event": "host_step", "n": 1e999}"#), Some(true));
        assert_eq!(
            wanted(r#" {"a": "\ud83d", "event": "adapter_signal"} "#),
            Some(false)
        );
        assert_eq!(wanted(r#"{"a": 1}"#), Some(true));
        assert_eq!(wanted(r#"{"event": ["adapter_signal"]}"#), Some(true));
        for odd in [
            r#"["adapter_signal"]"#,
            r#"{"event": "adapter_signal""#,
            r#"{"event": "adapter_signal", "event": "x"}"#,
            r#"{"event": "adapter_signal", "n": NaN}"#,
            r#"{"event": "\ud83d"}"#,
            "{\"event\": \"adapter_signal\", \"t\": \"\t\"}",
            "\u{feff}{}",
            "7",
        ] {
            assert_eq!(wanted(odd), None, "{odd}");
        }
        let long = format!(
            r#"{{"event": "adapter_signal", "n": {}}}"#,
            "7".repeat(4301)
        );
        assert_eq!(wanted(&long), None);
    }
}
