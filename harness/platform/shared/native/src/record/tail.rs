// harness/platform/shared/native/src/record/tail.rs
// Purpose: Reads a record that only grows (a *.jsonl of a run's folder) from where it was read to last
//   time, so what follows a run reads each line once.
// Used by: entries/signals.rs, host/needs_you.rs, host/requests.rs, record/rows.rs.

use std::fs::{File, Metadata};
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use std::time::SystemTime;

// How much of the end of what was read is kept, to tell a record that grew from one written anew.
const KEPT: usize = 256;
// The most read at one look (more only for a single longer line), so that a record of any size takes little
// memory: a look that stops there leaves the rest to the next one.
const PIECE: u64 = if cfg!(test) { 64 } else { 16 << 20 };

// (What was read is taken to stay as it is: Haskap only ever adds to a record.)
// Where a record was read to.
#[derive(Default)]
pub struct Tail {
    file: Option<Id>,
    changed: Option<SystemTime>,
    size: u64,
    // The end of its last whole line, and the bytes just before that.
    at: u64,
    end: Vec<u8>,
}

// What a look at a record found.
pub enum Look {
    // Nothing new since the last look.
    Same,
    // What was added since; ``anew``: all of it, as it is not the record read before. ``whole`` is its
    // whole lines, ``rest`` a last one still without its newline (given again at the next look). ``more``: the
    // look stopped before the end it saw.
    // ``from``: where ``whole`` begins in the record.
    More {
        anew: bool,
        from: u64,
        whole: String,
        rest: String,
        more: bool,
    },
}

// Which file one is: as its system numbers it (0, 0 where that is not told), and when it was made (a number is
// given again once its file is gone).
pub type Id = (u64, u64, Option<SystemTime>);

#[cfg(unix)]
pub fn number(m: &Metadata) -> Id {
    use std::os::unix::fs::MetadataExt;
    (m.dev(), m.ino(), m.created().ok())
}
#[cfg(not(unix))]
pub fn number(m: &Metadata) -> Id {
    (0, 0, m.created().ok())
}

// Returns: What ``file`` has from ``from`` on, up to ``size``: a piece of it past the first ``known`` bytes, or
//   as much as it takes to have the end of a line there.
fn piece(file: &mut File, from: u64, size: u64, known: usize) -> std::io::Result<Vec<u8>> {
    let mut data = Vec::new();
    file.seek(SeekFrom::Start(from))?;
    let mut left = file.take(size.saturating_sub(from));
    loop {
        let more = left.by_ref().take(PIECE + known as u64);
        let was = data.len();
        let got = { more }.read_to_end(&mut data)?;
        if got == 0 || data[was.max(known).min(data.len())..].contains(&b'\n') {
            return Ok(data);
        }
    }
}

impl Tail {
    // Reads what was added to the record at ``path`` since the last look, a piece at a time. (Who goes on
    //   goes on while there is ``more``, not until a look finds the Same: a program that may not write a
    //   record can still change its time, over and over.) One that cannot be read is an empty one.
    pub fn look(&mut self, path: &Path) -> Look {
        let read = crate::files::regular(path).and_then(|mut file| self.read(&mut file));
        read.unwrap_or_else(|_| {
            let was = self.file.is_some();
            *self = Tail::default();
            if was {
                Look::More {
                    anew: true,
                    from: 0,
                    whole: String::new(),
                    rest: String::new(),
                    more: false,
                }
            } else {
                Look::Same
            }
        })
    }

    // Reads what was added to the record open as ``file``, as look does. Errors: ``file``'s own.
    pub fn read(&mut self, file: &mut File) -> std::io::Result<Look> {
        let now = file.metadata()?;
        let (id, changed) = (Some(number(&now)), now.modified().ok());
        let grew = self.file == id && now.len() >= self.size;
        if grew && now.len() == self.size && changed == self.changed && changed.is_some() {
            return Ok(Look::Same);
        }
        let from = self.at - self.end.len() as u64;
        // (One of the same size and another time was written over: it is read whole again.)
        let mut anew = !grew || now.len() == self.size;
        let mut data = Vec::new();
        if !anew {
            data = piece(file, from, now.len(), self.end.len())?;
            anew = !data.starts_with(&self.end);
        }
        if anew {
            data = piece(file, 0, now.len(), 0)?;
            (self.at, self.end) = (0, Vec::new());
        }
        let (from, new) = if anew { (0, 0) } else { (from, self.end.len()) };
        let whole = data
            .iter()
            .rposition(|b| *b == b'\n')
            .map_or(new, |i| (i + 1).max(new));
        let last = from + data.len() as u64 >= now.len();
        let rest = if last { &data[whole..] } else { &[] };
        let look = Look::More {
            anew,
            from: from + new as u64,
            whole: String::from_utf8_lossy(&data[new..whole]).into_owned(),
            rest: String::from_utf8_lossy(rest).into_owned(),
            more: !last,
        };
        (self.file, self.changed, self.size) = (id, changed, from + data.len() as u64);
        self.at = from + whole as u64;
        self.end = data[whole.saturating_sub(KEPT)..whole].to_vec();
        Ok(look)
    }
}

// Yields: The lines of ``text`` as Python reads a text file's: ended by \n, \r\n or \r.
pub fn lines(text: &str) -> impl Iterator<Item = &str> {
    let mut left = text;
    std::iter::from_fn(move || {
        if left.is_empty() {
            return None;
        }
        let end = left.find(['\n', '\r']).unwrap_or(left.len());
        let line = &left[..end];
        let gone = &left[end..];
        left = gone
            .strip_prefix("\r\n")
            .or_else(|| gone.get(1..))
            .unwrap_or("");
        Some(line)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn seen(tail: &mut Tail, path: &Path) -> Option<(bool, String, String)> {
        match tail.look(path) {
            Look::Same => None,
            Look::More {
                anew, whole, rest, ..
            } => Some((anew, whole, rest)),
        }
    }

    #[test]
    fn a_line_is_given_once_and_a_record_written_anew_whole() {
        let path = std::env::temp_dir().join(format!("haskap-tail-{}", std::process::id()));
        let (mut tail, some) = (Tail::default(), |a: bool, b: &str, c: &str| {
            Some((a, b.to_string(), c.to_string()))
        });
        assert_eq!(seen(&mut tail, &path), None);
        std::fs::write(&path, "one\ntw").unwrap();
        assert_eq!(seen(&mut tail, &path), some(true, "one\n", "tw"));
        assert_eq!(seen(&mut tail, &path), None);
        let mut more = File::options().append(true).open(&path).unwrap();
        more.write_all(b"o\n").unwrap();
        assert_eq!(seen(&mut tail, &path), some(false, "two\n", ""));
        more.write_all(b"three").unwrap();
        assert_eq!(seen(&mut tail, &path), some(false, "", "three"));
        std::fs::write(&path, "other\nlines, more than there were\n").unwrap();
        assert_eq!(
            seen(&mut tail, &path),
            some(true, "other\nlines, more than there were\n", "")
        );
        std::fs::write(&path, "short\n").unwrap();
        assert_eq!(seen(&mut tail, &path), some(true, "short\n", ""));
        std::fs::remove_file(&path).unwrap();
        assert_eq!(seen(&mut tail, &path), some(true, "", ""));
        assert_eq!(seen(&mut tail, &path), None);
    }

    #[test]
    fn a_long_record_is_read_a_piece_at_a_time() {
        let path = std::env::temp_dir().join(format!("haskap-pieces-{}", std::process::id()));
        let all: String = (0..90)
            .map(|i| format!("{i} {}\n", "x".repeat(if i == 40 { 900 } else { i })))
            .collect();
        std::fs::write(&path, format!("{all}half")).unwrap();
        let (mut tail, mut got, mut looks) = (Tail::default(), String::new(), 0);
        while let Some((anew, whole, rest)) = seen(&mut tail, &path) {
            assert_eq!(anew, looks == 0);
            assert!(whole.ends_with('\n') && whole.len() < 1100);
            got += &whole;
            looks += 1;
            assert_eq!(rest, if got == all { "half" } else { "" });
        }
        assert!(got == all && looks > 20);
        // (At its end there is no more, whatever its time says.)
        let end = |tail: &mut Tail| match tail.look(&path) {
            Look::More { anew, more, .. } => (anew, more),
            Look::Same => (false, false),
        };
        let mut tail = Tail::default();
        while end(&mut tail).1 {}
        let file = File::options().append(true).open(&path).unwrap();
        file.set_modified(SystemTime::UNIX_EPOCH).unwrap();
        assert_eq!(end(&mut tail), (true, true));
        std::fs::remove_file(&path).unwrap();
    }

    #[test]
    fn lines_end_as_python_ends_them() {
        assert_eq!(
            lines("a\r\nb\rc\n\nd").collect::<Vec<_>>(),
            ["a", "b", "c", "", "d"]
        );
        assert_eq!(lines("a\n").count(), 1);
    }
}
