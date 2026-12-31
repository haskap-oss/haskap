// harness/platform/shared/native/src/record/rows.rs
// Purpose: The rows of a run's own record (audit.jsonl) that say how the run goes on, without the files and
//   log lines its entries' work gave (adapter_signal), which are most of a long run's record: of those only
//   the files written are kept, for the page of what the run made. Each line is looked through once, and of a row
//   it is kept what happened and where its line is in the record, to be read again when it is asked for. A row is given as
//   its line, which Python reads (harness/record/jsonl.py), and whatever is out of the ordinary is Python's to read and to refuse:
//   a record that is not there or not a plain file, or that has a line this cannot vouch for.
// Used by: lib.rs (harness/record/jsonl.py: read_steps), ui/run_steps.rs, host/needs_you.rs, host/deliverables.rs, host/estimate.rs.

use std::fs::{File, OpenOptions};
use std::io::{self, BufReader, Error, Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};

use indexmap::IndexSet;
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use serde::Deserialize;
use serde_json::Value;

use super::kept::Kept;
use super::tail::{Look, Tail};
use crate::py::{Text, is_space, long_number};
use crate::val::{self, Val};

// The rows left out.
pub const SIGNAL: &str = "adapter_signal";

// The runs, and the bytes, of what is kept.
static READ: Kept<Rows> = Kept::within(256, 64 << 20);
static MADE: AtomicU64 = AtomicU64::new(1);

#[derive(Default)]
struct Rows {
    // Which reading of a record this is: another number for one read anew.
    made: u64,
    tail: Tail,
    given: Vec<Given>,
    // What happened, each once.
    events: IndexSet<Box<str>>,
    // How long the lines are that are kept as they are.
    kept: usize,
    // The files its entries' work wrote or removed, and whether one is said in a way this cannot vouch for.
    files: Vec<Written>,
    odd_files: bool,
    // A last line still without its newline.
    rest: String,
    // A line is Python's to read, so all of the record is.
    odd: bool,
    // It holds what Python's text files end a line at too, or what may have been no text.
    mixed: bool,
}

// A row given: what happened (which of Rows' events; nothing where its "event" is no text), and its line.
struct Given {
    event: u32,
    line: Line,
}

enum Line {
    // Where it is in the record, and how long.
    At(u64, u32),
    // As it is, where what is read of the record is not its very bytes.
    Kept(Box<str>),
}

// Reads lines of a record again, in their order.
struct Again<'a> {
    file: BufReader<&'a File>,
    at: u64,
}

impl<'a> Again<'a> {
    fn new(mut file: &'a File) -> io::Result<Self> {
        file.seek(SeekFrom::Start(0))?;
        let file = BufReader::with_capacity(1 << 17, file);
        Ok(Again { file, at: 0 })
    }

    // Returns: Line ``line``. Errors: The file's, or one of a record that is no longer what was read.
    fn text(&mut self, line: &Line) -> io::Result<String> {
        let (at, len) = match line {
            Line::At(at, len) => (*at, *len as usize + 1),
            Line::Kept(text) => return Ok(text.to_string()),
        };
        self.file.seek_relative(at as i64 - self.at as i64)?;
        let mut text = vec![0; len];
        self.file.read_exact(&mut text)?;
        self.at = at + len as u64;
        let whole = text.pop() == Some(b'\n') && !text.contains(&b'\n');
        let text = String::from_utf8(text).ok().filter(|_| whole);
        text.ok_or_else(|| Error::other("another record"))
    }
}

// A file under outputs/ that a step wrote, or any it removed, as its live signals say.
pub struct Written {
    pub state: Text,
    pub ts: Text,
    pub removed: bool,
    pub path: Text,
    pub size: Val,
}

#[derive(Deserialize)]
struct Row {
    #[serde(default)]
    event: Value,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct FileRow {
    signal: Value,
    state: Value,
    ts: Value,
    change: Value,
    path: Value,
    size: Value,
}

// Returns: The file that signal ``text`` tells of, None for a signal of something else. Errors: Where Python has to say what
//   it is.
fn written(text: &str) -> Result<Option<Written>, ()> {
    if !text.contains(r#""file""#) {
        return Ok(None);
    }
    let row: FileRow = serde_json::from_str(text).map_err(|_| ())?;
    let (true, Some(state)) = (row.signal == "file", row.state.as_str()) else {
        return Ok(None);
    };
    let text = |value: &Value| match value {
        Value::Null => Ok(Text::default()),
        Value::String(s) => Ok(Text::from(&**s)),
        _ => Err(()),
    };
    let (removed, path) = (row.change == "removed", text(&row.path)?);
    if !removed && !path.starts_with("outputs/") {
        return Ok(None);
    }
    Ok(Some(Written {
        state: state.into(),
        ts: text(&row.ts)?,
        removed,
        path,
        size: { val::loaded(row.size.to_string().as_bytes()) }
            .map_err(|_| ())?
            .ok_or(())?,
    }))
}

// Returns: What happened by the row that line ``text`` is; None where Python has to say what it is.
fn event(text: &str) -> Option<Box<str>> {
    if !text.trim_start().starts_with('{') || long_number(text) {
        return None;
    }
    let row: Row = serde_json::from_str(text).ok()?;
    Some(row.event.as_str().unwrap_or_default().into())
}

fn is_mixed(text: &str) -> bool {
    text.contains(['\r', '\u{fffd}'])
}

// Returns: The record at ``path``, open to be read: never through a link, never one that waits.
fn open(path: &Path) -> io::Result<File> {
    let mut how = OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut how, libc::O_NOFOLLOW | libc::O_NONBLOCK);
    how.open(path)
}

impl Rows {
    // Reads what was added to the record at ``path`` since the last look. Errors: The file's, or one of a
    //   record larger than ``cap``.
    // Returns: The record, open.
    fn look(&mut self, path: &Path, cap: u64) -> io::Result<File> {
        loop {
            let mut file = open(path)?;
            let about = file.metadata()?;
            if !about.is_file() || about.len() > cap {
                return Err(Error::other("not a record to read here"));
            }
            let Look::More {
                anew,
                from,
                whole,
                rest,
                more,
            } = self.tail.read(&mut file)?
            else {
                return Ok(file);
            };
            if anew {
                *self = Rows {
                    made: MADE.fetch_add(1, Ordering::Relaxed),
                    tail: std::mem::take(&mut self.tail),
                    ..Rows::default()
                };
            }
            self.rest = rest;
            self.mixed |= is_mixed(&whole);
            // (Text that was none may be longer or shorter here than there.)
            let exact = !whole.contains('\u{fffd}');
            for line in whole.split('\n').filter(|l| !l.chars().all(is_space)) {
                match event(line) {
                    Some(event) if *event == *SIGNAL => match written(line) {
                        Ok(file) => self.files.extend(file),
                        Err(()) => self.odd_files = true,
                    },
                    Some(event) => {
                        let at = from + (line.as_ptr().addr() - whole.as_ptr().addr()) as u64;
                        let line = match u32::try_from(line.len()) {
                            Ok(long) if exact => Line::At(at, long),
                            _ => {
                                self.kept += line.len();
                                Line::Kept(line.into())
                            }
                        };
                        let event = self.events.insert_full(event).0 as u32;
                        self.given.push(Given { event, line });
                    }
                    None => self.odd = true,
                }
            }
            if !more {
                return Ok(file);
            }
        }
    }

    // Returns: About how many bytes this takes.
    fn bytes(&self) -> usize {
        let files = self
            .files
            .iter()
            .map(|f| f.path.as_ref().len() + f.state.as_ref().len() + f.ts.as_ref().len());
        self.kept
            + self.rest.len()
            + self.given.len() * size_of::<Given>()
            + self.files.len() * size_of::<Written>()
            + files.sum::<usize>()
            + self.events.iter().map(|e| e.len()).sum::<usize>()
    }
}

// Returns: What ``answer`` makes of the rows of the record at ``path``; None where Python has to read it itself.
fn read<T>(
    py: Python<'_>,
    path: &Path,
    cap: u64,
    answer: impl FnOnce(&Rows, &File) -> Option<T>,
) -> Option<T> {
    let rows = READ.of(py, path);
    let mut rows = rows.lock_py_attached(py).unwrap_or_else(|e| e.into_inner());
    let me: &mut Rows = &mut rows;
    let Ok(file) = py.detach(|| me.look(path, cap)) else {
        *me = Rows::default();
        READ.weighs(py, path, 0);
        return None;
    };
    READ.weighs(py, path, me.bytes());
    if me.odd { None } else { answer(me, &file) }
}

// How far the lines of a record were taken: which reading of it, and how many of its lines.
pub type Taken = (u64, usize);

// Returns: The lines of the record at ``path``, but the signals', in their order: those past ``taken``, where it
//   is still the record that was read then, else all; and how far they go. None where Python has to read
//   it itself.
pub fn past(py: Python<'_>, path: &Path, cap: u64, taken: Taken) -> Option<(Vec<String>, Taken)> {
    read(py, path, cap, |rows, file| {
        let from = if taken.0 == rows.made { taken.1 } else { 0 };
        let lines = || -> io::Result<Vec<String>> {
            let mut again = Again::new(file)?;
            let more = rows.given.iter().skip(from);
            more.map(|r| again.text(&r.line)).collect()
        };
        let lines = if from < rows.given.len() {
            py.detach(lines).ok()?
        } else {
            Vec::new()
        };
        Some((lines, (rows.made, rows.given.len())))
    })
}

// Returns: The lines of the record at ``path``, but the signals', in their order; None where Python has to read
//   it itself.
pub fn steps(py: Python<'_>, path: &Path, cap: u64) -> Option<Vec<String>> {
    past(py, path, cap, (0, 0)).map(|(lines, _)| lines)
}

// Returns: The lines of the record at ``path`` whose event is one of ``events`` (no signal), with a last one still
//   without its newline whatever it is; None where it has to be read some other way: a line of it is not plainly
//   one row, or no text as UTF-8 has it.
pub fn of(py: Python<'_>, path: &Path, cap: u64, events: &[&str]) -> Option<Vec<String>> {
    read(py, path, cap, |rows, file| {
        if rows.mixed || is_mixed(&rows.rest) {
            return None;
        }
        let wanted: Vec<bool> = rows.events.iter().map(|e| events.contains(&&**e)).collect();
        let lines = || -> io::Result<Vec<String>> {
            let mut again = Again::new(file)?;
            let mine = rows.given.iter().filter(|r| wanted[r.event as usize]);
            mine.map(|r| again.text(&r.line)).collect()
        };
        let mut out = py.detach(lines).ok()?;
        out.push(rows.rest.clone());
        Some(out)
    })
}

// Hands ``each`` the files the work at the record at ``path`` wrote and removed, in their order.
// Returns: Whether it could: not where the record has to be read some other way.
pub fn files(py: Python<'_>, path: &Path, cap: u64, each: impl FnMut(&Written)) -> bool {
    let all = read(py, path, cap, |rows, _| {
        (!rows.odd_files).then(|| rows.files.iter().for_each(each))
    });
    all.is_some()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_line_says_what_happened_only_where_it_is_plain() {
        let wanted = |line| event(line).map(|e| *e != *SIGNAL);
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
