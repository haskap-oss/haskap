// harness/platform/shared/native/src/record/added.rs
// Purpose: Lines added to a record (a *.jsonl that only grows), so that a full disk never spoils it: a write cut off
//   half way is taken back before its caller is told, and where even that fails nothing more is added behind it. Half a
//   line would otherwise be joined to the next one, and no reader could ever read the record again.
// Used by: record/disk_line.rs, record/jsonl.rs, runtime/proxy_state.rs.
//
// Another program may add to the same record meanwhile (the server beside a run). So what is taken back is looked at
// first: the record is cut only where the half line is the last of it; with a line of another's behind it, it is made
// blank, which every reader skips; and where another took it back already, nothing is left to do.

use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

// A piece of a write that was cut off: where it is in the record, and what.
type Piece = (u64, Vec<u8>);

// A record that is open to be read and added to.
pub struct Added {
    pub file: Arc<File>,
    path: PathBuf,
    // The pieces that are still to be taken back. (Its place in the file is one for all who read and write it: who has
    // this has its turn.)
    torn: Mutex<Vec<Piece>>,
}

// Flushes ``file`` to the disk.
pub fn flush(file: &File) -> io::Result<()> {
    #[cfg(unix)]
    return rustix::fs::fsync(file).map_err(Into::into);
    #[cfg(not(unix))]
    file.sync_all()
}

// Has ``how`` open no link.
fn no_link(how: &mut OpenOptions) -> &mut OpenOptions {
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(how, libc::O_NOFOLLOW);
    how
}

// Returns: Whether ``a`` and ``b`` are one file. (Where that is not told: that they are.)
fn same(a: &File, b: &File) -> io::Result<bool> {
    let (a, b) = (a.metadata()?, b.metadata()?);
    Ok(super::tail::number(&a) == super::tail::number(&b))
}

// Adds ``data`` to ``file``, and to ``torn`` what of it was written where it cannot be written whole.
fn write(mut file: &File, data: &[u8], torn: &mut Vec<Piece>) -> io::Result<()> {
    let mut left = data;
    while !left.is_empty() {
        let n = match file.write(left) {
            Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
            Ok(n) => n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        };
        let (written, rest) = left.split_at(n);
        if !(torn.is_empty() && rest.is_empty()) {
            torn.push((file.stream_position()? - n as u64, written.into()));
        }
        left = rest;
    }
    torn.clear();
    Ok(())
}

// Takes piece ``data`` at ``at`` of ``file`` (which is at ``path``) back.
fn take_back(mut file: &File, path: &Path, (at, data): &Piece) -> io::Result<()> {
    let (size, end) = (file.metadata()?.len(), at + data.len() as u64);
    let mut there = vec![0; data.len()];
    if size < end {
        return Ok(());
    }
    file.seek(SeekFrom::Start(*at))?;
    file.read_exact(&mut there)?;
    if there != *data {
        return Ok(());
    }
    let last = size == end;
    if cfg!(unix) && last && file.set_len(*at).is_ok() {
        return Ok(());
    }
    // (A file open to be added to is written at its end alone, and on Windows not cut.)
    let mut own = no_link(OpenOptions::new().write(true)).open(path)?;
    if !same(file, &own)? {
        return Err(io::Error::other("another file is in its place"));
    }
    if last {
        return own.set_len(*at);
    }
    own.seek(SeekFrom::Start(*at))?;
    own.write_all(&vec![b' '; data.len()])
}

impl Added {
    // Opens record ``path``, made for ``mode`` where there is none; never through a link.
    pub fn open(path: &Path, mode: u32) -> io::Result<Added> {
        let mut how = OpenOptions::new();
        how.read(true).append(true).create(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut how, mode);
        #[cfg(not(unix))]
        let _ = mode;
        Ok(Added {
            file: Arc::new(no_link(&mut how).open(path)?),
            path: path.into(),
            torn: Mutex::default(),
        })
    }

    fn turn(&self) -> MutexGuard<'_, Vec<Piece>> {
        self.torn.lock().unwrap_or_else(PoisonError::into_inner)
    }

    // Adds ``data``, whole lines: all of it, or nothing. Errors: The write's; and for as long as half a line of an
    // earlier one is still there, why it cannot be taken back.
    pub fn add(&self, data: &[u8]) -> io::Result<()> {
        let mut torn = self.turn();
        self.mend(&mut torn)?;
        let out = write(&self.file, data, &mut torn);
        if out.is_err() {
            // (Where it fails, the next to add something tries again.)
            let _ = self.mend(&mut torn);
        }
        out
    }

    fn mend(&self, torn: &mut Vec<Piece>) -> io::Result<()> {
        while let Some(piece) = torn.last() {
            take_back(&self.file, &self.path, piece)?;
            torn.pop();
        }
        Ok(())
    }

    // Adds ``data`` as add does, after a line end of its own where the record's last line was cut off (by a crash).
    pub fn add_apart(&self, data: &[u8]) -> io::Result<()> {
        let mut last = *b"\n";
        {
            let _turn = self.turn();
            let mut file = &*self.file;
            if file.metadata()?.len() > 0 {
                file.seek(SeekFrom::End(-1))?;
                file.read_exact(&mut last)?;
            }
        }
        if last == *b"\n" {
            return self.add(data);
        }
        self.add(&[b"\n", data].concat())
    }

    // Returns: All that is in it, or its size where that is more than ``cap``.
    pub fn read(&self, cap: u64) -> io::Result<Result<Vec<u8>, u64>> {
        let _turn = self.turn();
        let mut file = &*self.file;
        let size = file.metadata()?.len();
        if size > cap {
            return Ok(Err(size));
        }
        let mut out = Vec::with_capacity(size as usize);
        file.seek(SeekFrom::Start(0))?;
        file.take(size).read_to_end(&mut out)?;
        Ok(Ok(out))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Returns: A record of its own holding ``text``, whose last ``half`` bytes are a write that was cut off.
    fn torn(name: &str, text: &str, half: usize) -> (PathBuf, Added) {
        let path = std::env::temp_dir().join(format!("haskap-added-{}-{name}", std::process::id()));
        std::fs::write(&path, text).unwrap();
        let record = Added::open(&path, 0o600).unwrap();
        let at = text.len() - half;
        record
            .turn()
            .push((at as u64, text.as_bytes()[at..].into()));
        (path, record)
    }

    #[test]
    fn half_a_line_is_cut_before_the_next_is_added() {
        let (path, record) = torn("cut", "{}\n{\"a\"", 4);
        record.add(b"{\"b\":1}\n").unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"{}\n{\"b\":1}\n");
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn half_a_line_with_anothers_behind_it_is_made_blank() {
        let (path, record) = torn("blank", "{}\n{\"a\"", 4);
        let other = Added::open(&path, 0o600).unwrap();
        other.add(b"{\"c\":1}\n").unwrap();
        record.add(b"{\"b\":1}\n").unwrap();
        assert_eq!(
            std::fs::read(&path).unwrap(),
            b"{}\n    {\"c\":1}\n{\"b\":1}\n"
        );
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn what_another_took_back_is_left_as_it_is() {
        let (path, record) = torn("gone", "{}\n{\"a\"", 4);
        std::fs::write(&path, "{}\n{\"other\":1}\n").unwrap();
        record.add(b"{\"b\":1}\n").unwrap();
        assert_eq!(
            std::fs::read(&path).unwrap(),
            b"{}\n{\"other\":1}\n{\"b\":1}\n"
        );
        std::fs::remove_file(path).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn nothing_is_added_behind_half_a_line_that_cannot_be_taken_back() {
        let (path, mut record) = torn("kept", "{}\n{\"a\"", 4);
        // (Open to be read alone, so that it cannot be cut, and its name gone.)
        let (open, away) = (record.file.clone(), path.with_extension("away"));
        record.file = Arc::new(File::open(&path).unwrap());
        std::fs::rename(&path, &away).unwrap();
        for _ in 0..2 {
            assert!(record.add(b"{\"b\":1}\n").is_err());
            assert_eq!(std::fs::read(&away).unwrap(), b"{}\n{\"a\"");
        }
        std::fs::rename(&away, &path).unwrap();
        record.file = open;
        record.add(b"{\"b\":1}\n").unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"{}\n{\"b\":1}\n");
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn a_line_cut_off_by_a_crash_keeps_a_line_of_its_own() {
        let (path, record) = torn("crash", "{}\n{\"a\"", 4);
        record.turn().clear();
        record.add_apart(b"{\"b\":1}\n").unwrap();
        record.add_apart(b"{\"c\":1}\n").unwrap();
        assert_eq!(
            std::fs::read(&path).unwrap(),
            b"{}\n{\"a\"\n{\"b\":1}\n{\"c\":1}\n"
        );
        std::fs::remove_file(path).unwrap();
    }
}
