// harness/platform/shared/native/src/crews/copies.rs
// Purpose: The files a crew's step travels with, as a tar: a working copy packed, a teammate's copy unpacked, and a
//   teammate's Git patch looked through before Git sees it. What comes from a teammate is never trusted: only plain
//   files and folders at paths inside the copy and outside .git are written, and anything not understood is refused.
// Used by: harness/crews/copies.py.

use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, BufWriter, Read, Write};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use pyo3::prelude::*;

use crate::disk::{Name, bytes_of, open_new, path_of, refused_at, set_mode};
use crate::entries::archive::{Kind, Tar};
use crate::entries::unpack::write;
use crate::py::Text;
use crate::pyre::{self, Lazy, Re};
use crate::walk::{self, Folder, Walk};

// A tar is made of blocks this large, and ends at a multiple of so many of them.
const BLOCK: usize = 512;
const RECORD: u64 = 20 * BLOCK as u64;
// The largest number a header's field for sizes and times holds.
const FIELD: u64 = 1 << 33;

// Returns: Whether ``name`` is Git's own folder's (in any case: some disks have ".GIT" and ".git" as one).
fn is_git(name: &[u8]) -> bool {
    name.eq_ignore_ascii_case(b".git")
}

// Returns: Whether relative path ``path`` (with "/") stays inside its folder and outside .git.
fn is_safe(path: &[u8]) -> bool {
    let drive = matches!(path, [letter, b':', ..] if letter.is_ascii_alphabetic());
    let odd = path.iter().any(|b| matches!(b, b'\\' | 0));
    !drive
        && !odd
        && path
            .split(|b| *b == b'/')
            .all(|part| !matches!(part, b"" | b"." | b"..") && !is_git(part))
}

// ------------------------------------------------------------------ packing

// Returns: Whether ``path`` with metadata ``about`` is a program.
fn is_program(path: &Path, about: &fs::Metadata) -> bool {
    #[cfg(unix)]
    {
        let _ = path;
        std::os::unix::fs::PermissionsExt::mode(&about.permissions()) & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        let _ = about;
        let ending = path.extension().map(|e| e.to_ascii_lowercase());
        ending.is_some_and(|e| ["exe", "bat", "cmd", "com"].iter().any(|p| e == *p))
    }
}

// Returns: The header block of a member: its ``name`` (what of it fits; a sign it cannot hold is "?"), ``mode``,
//   ``size``, time ``mtime`` and ``kind``.
fn header(name: &str, mode: u32, size: u64, mtime: u64, kind: u8) -> [u8; BLOCK] {
    let mut out = [0; BLOCK];
    let mut put = |at: usize, bytes: &[u8]| out[at..at + bytes.len()].copy_from_slice(bytes);
    let plain = name.chars().take(100);
    let plain: Vec<u8> = plain
        .map(|c| u8::try_from(c).ok().filter(u8::is_ascii).unwrap_or(b'?'))
        .collect();
    put(0, &plain);
    put(
        100,
        format!("{mode:07o}\0{:07o}\0{:07o}\0", 0, 0).as_bytes(),
    );
    put(
        124,
        format!("{size:011o}\0{mtime:011o}\0        ").as_bytes(),
    );
    put(156, &[kind]);
    put(257, b"ustar\x0000");
    let sum: u32 = out.iter().map(|b| u32::from(*b)).sum();
    out[148..155].copy_from_slice(format!("{sum:06o}\0").as_bytes());
    out
}

// A tar as it is written.
struct Writer(BufWriter<File>, u64);

impl Writer {
    fn put(&mut self, bytes: &[u8]) -> io::Result<()> {
        self.1 += bytes.len() as u64;
        self.0.write_all(bytes)
    }

    // Adds nothing up to the next multiple of ``of``.
    fn fill(&mut self, of: u64) -> io::Result<()> {
        let left = self.1.next_multiple_of(of) - self.1;
        self.put(&vec![0; left as usize])
    }

    // Adds a member's header, and before it one with what that cannot hold: a long name or one that is not plain
    //   ASCII, a size or a time too large, a time before 1970.
    fn member(
        &mut self,
        path: &[u8],
        mode: u32,
        size: u64,
        mtime: i64,
        kind: u8,
    ) -> io::Result<()> {
        let mut more: Vec<(&str, Vec<u8>)> = vec![];
        if !path.is_ascii() || path.len() > 100 {
            more.push(("path", path.to_vec()));
        }
        if size >= FIELD {
            more.push(("size", size.to_string().into()));
        }
        let time = u64::try_from(mtime).ok().filter(|t| *t < FIELD);
        if time.is_none() {
            more.push(("mtime", mtime.to_string().into()));
        }
        if !more.is_empty() {
            let mut rows = Vec::new();
            if std::str::from_utf8(path).is_err() {
                rows.extend_from_slice(b"21 hdrcharset=BINARY\n");
            }
            for (key, value) in more {
                // (A row starts with its own length, that number included.)
                let bare = key.len() + value.len() + 3;
                let mut long = 0;
                while bare + long.to_string().len() != long {
                    long = bare + long.to_string().len();
                }
                rows.extend_from_slice(format!("{long} {key}=").as_bytes());
                rows.extend_from_slice(&value);
                rows.push(b'\n');
            }
            self.put(&header("././@PaxHeader", 0, rows.len() as u64, 0, b'x'))?;
            self.put(&rows)?;
            self.fill(BLOCK as u64)?;
        }
        // (Each byte of a name that is not text is one sign it cannot hold.)
        let name = path.utf8_chunks().fold(String::new(), |all, c| {
            all + c.valid() + &"?".repeat(c.invalid().len())
        });
        let size = if size < FIELD { size } else { 0 };
        self.put(&header(&name, mode, size, time.unwrap_or(0), kind))
    }
}

// Why files could not be packed or unpacked: a reason harness/crews/copies.py has the words for, with the path or the
// words it is about, or an error as Python has it.
enum Stop {
    Refused(&'static str, Vec<u8>),
    Raised(PyErr),
}

impl Stop {
    // Returns: What makes the system's error about ``path`` a Stop.
    fn at(path: &Path) -> impl Fn(io::Error) -> Stop {
        move |error| Stop::Raised(refused_at(&error, path))
    }
}

// The most files and bytes a copy may hold, and what was counted so far.
struct Room {
    files: u64,
    bytes: u64,
    most: (u64, u64),
}

impl Room {
    // Counts a file of ``size`` bytes. Errors: ``larger`` when it is one too many.
    fn take(&mut self, size: u64) -> Result<(), Stop> {
        self.files += 1;
        self.bytes = self.bytes.saturating_add(size);
        if self.files > self.most.0 || self.bytes > self.most.1 {
            return Err(Stop::Refused("larger", vec![]));
        }
        Ok(())
    }
}

// Adds the plain files and folders in folder ``here`` (``at`` in the tar) to ``tar``. (A folder that cannot be listed
//   is left out, and a file that is gone, or a link by now; to is the tar's own path.)
// Returns: The names of its folders, whose own files are not added yet.
fn pack_folder(
    tar: &mut Writer,
    room: &mut Room,
    to: &Path,
    (here, at): (&Folder, &[u8]),
) -> Result<Vec<OsString>, Stop> {
    let (mut folders, mut files) = (vec![], vec![]);
    for (name, kind) in here.list().unwrap_or_default() {
        match kind {
            walk::Kind::Folder if !is_git(name.as_encoded_bytes()) => folders.push(name),
            walk::Kind::File => files.push(name),
            _ => {}
        }
    }
    folders.sort();
    files.sort();
    for name in &folders {
        let path = [path_in(at, name).as_slice(), b"/"].concat();
        tar.member(&path, 0o755, 0, 0, b'5').map_err(Stop::at(to))?;
    }
    for name in &files {
        let from = here.path.join(name);
        let file = match here.file(name) {
            Err(e) if walk::is_gone(&e) => continue,
            file => file.map_err(Stop::at(&from))?,
        };
        let about = file.metadata().map_err(Stop::at(&from))?;
        room.take(about.len())?;
        let mode = if is_program(&from, &about) {
            0o755
        } else {
            0o644
        };
        let mtime = about
            .modified()
            .map_or(0, |time| match time.duration_since(UNIX_EPOCH) {
                Ok(after) => after.as_secs() as i64,
                Err(before) => -(before.duration().as_secs() as i64),
            });
        tar.member(&path_in(at, name), mode, about.len(), mtime, b'0')
            .map_err(Stop::at(to))?;
        let copied = io::copy(&mut file.take(about.len()), &mut tar.0).map_err(Stop::at(&from))?;
        tar.1 += copied;
        if copied != about.len() {
            return Err(Stop::at(&from)(io::Error::other("unexpected end of data")));
        }
        tar.fill(BLOCK as u64).map_err(Stop::at(to))?;
    }
    Ok(folders)
}

// Returns: The path in the tar of ``name`` in the folder at ``at``.
fn path_in(at: &[u8], name: &OsStr) -> Vec<u8> {
    let name = bytes_of(name);
    if at.is_empty() {
        name
    } else {
        [at, &name].join(&b'/')
    }
}

// Packs folder ``from``, which an agent may be changing at that very moment, into the tar ``to``: no link is followed.
// Returns: The files and bytes packed.
fn pack(from: &Path, to: &Path, most: (u64, u64)) -> Result<(u64, u64), Stop> {
    let file = File::create(to).map_err(Stop::at(to))?;
    let mut tar = Writer(BufWriter::with_capacity(1 << 18, file), 0);
    let mut room = Room {
        files: 0,
        bytes: 0,
        most,
    };
    if let Ok(root) = Folder::open(from) {
        let mut todo = Walk::new(root, Text::default());
        while let Some((rel, here)) = todo.next() {
            let Ok(here) = here else {
                continue;
            };
            let at = bytes_of(walk::path_of(&rel).map_err(Stop::Raised)?.as_os_str());
            for name in pack_folder(&mut tar, &mut room, to, (&here, &at))?
                .into_iter()
                .rev()
            {
                let rel = walk::within(&rel, &walk::text(&name));
                todo.push(&here, name, rel);
            }
        }
    }
    tar.put(&[0; 2 * BLOCK])
        .and_then(|()| tar.fill(RECORD))
        .and_then(|()| tar.0.flush())
        .map_err(Stop::at(to))?;
    Ok((room.files, room.bytes))
}

// ------------------------------------------------------------------ unpacking

// Returns: The place of member ``path`` under ``root``. Errors: "outside" for one a link would lead elsewhere.
fn place(root: &Path, path: &Name) -> Result<PathBuf, Stop> {
    let mut at = root.to_path_buf();
    for part in path.split(|b| *b == b'/') {
        at.push(path_of(part));
        if fs::symlink_metadata(&at).is_ok_and(|about| about.is_symlink()) {
            return Err(Stop::Refused("outside", path.to_vec()));
        }
    }
    Ok(at)
}

// Unpacks ``tar`` into folder ``to``. Returns: The files written.
fn unpack(tar: &mut Tar, to: &Path, most: (u64, u64)) -> Result<u64, Stop> {
    fs::create_dir_all(to).map_err(Stop::at(to))?;
    let root = fs::canonicalize(to).map_err(Stop::at(to))?;
    let mut room = Room {
        files: 0,
        bytes: 0,
        most,
    };
    while let Some(member) = tar.next().map_err(Stop::Raised)? {
        let end = member.name.iter().rposition(|b| *b != b'/');
        let path = &member.name[..end.map_or(0, |at| at + 1)];
        if !is_safe(path) {
            return Err(Stop::Refused("path", path.to_vec()));
        }
        let there = place(&root, path)?;
        match member.kind() {
            Kind::File => {}
            Kind::Folder => {
                fs::create_dir_all(&there).map_err(Stop::at(&there))?;
                continue;
            }
            _ => return Err(Stop::Refused("kind", path.to_vec())),
        }
        // (A size below nothing is no file's: the archive's reader refuses it once its data is read.)
        room.take(u64::try_from(member.size).unwrap_or_default())?;
        if let Some(folder) = there.parent() {
            fs::create_dir_all(folder).map_err(Stop::at(folder))?;
        }
        if there.exists() && !there.is_file() {
            return Err(Stop::Refused("twice", path.to_vec()));
        }
        let mut out = open_new(&there).map_err(Stop::at(&there))?;
        write(tar, &member, &mut out, &there).map_err(Stop::Raised)?;
        let mode = if member.mode & 0o111 != 0 {
            0o755
        } else {
            0o644
        };
        set_mode(&out, mode).map_err(Stop::at(&there))?;
    }
    Ok(room.files)
}

// ------------------------------------------------------------------ a teammate's patch

static CHANGED: Lazy = Lazy::new(|| Re::new(r#"diff --git "?a/(.+?)"? "?b/(.+?)"?"#, ""));
static LINK: Lazy = Lazy::new(|| {
    Re::new(
        r"(?:(?:new file mode|new mode|old mode|deleted file mode)|index [0-9a-f]+\.\.[0-9a-f]+) 120000",
        "",
    )
});

// Returns: Why Git patch ``patch`` may not be applied to a working copy: ("path", the path outside it or in .git) or
//   ("link", "") for a link it would make; None when it may.
fn patch_problem(patch: &[u8]) -> Option<(&'static str, String)> {
    let git = |path: &str| {
        path.strip_prefix("a/")
            .or(path.strip_prefix("b/"))
            .map(String::from)
    };
    for raw in patch.split(|b| *b == b'\n') {
        // (Most lines are the change's own: told by their first letters, before anything is made of them.)
        if !matches!(
            raw.first(),
            Some(b'd' | b'-' | b'+' | b'r' | b'c' | b'n' | b'o' | b'i')
        ) {
            continue;
        }
        let line = String::from_utf8_lossy(raw);
        let line = line.trim_end_matches('\r');
        let starts = |all: &[&str]| all.iter().find_map(|start| line.strip_prefix(start));
        let paths = if line.starts_with("diff --git ") {
            CHANGED.whole(line).map_or(vec![String::new()], |found| {
                [1, 2]
                    .map(|part| found.get(part).unwrap_or_default().to_string())
                    .into()
            })
        } else if let Some(path) = starts(&["--- ", "+++ "]) {
            match pyre::strip(path).trim_matches('"') {
                "/dev/null" => continue,
                path => vec![git(path).unwrap_or_default()],
            }
        } else if let Some(path) = starts(&["rename from ", "rename to ", "copy from ", "copy to "])
        {
            vec![path.trim_matches('"').into()]
        } else if LINK.starts(line).is_some() {
            return Some(("link", String::new()));
        } else {
            continue;
        };
        if let Some(path) = paths.into_iter().find(|path| !is_safe(path.as_bytes())) {
            return Some(("path", path));
        }
    }
    None
}

#[pymodule(name = "crew_copies")]
pub mod part {
    use pyo3::types::PyBytes;

    use super::*;

    // What came of a copy: (the files, their bytes), or why not and what that is about.
    type Told<'py> = (u64, u64, &'static str, Bound<'py, PyBytes>);

    fn told(py: Python<'_>, made: Result<(u64, u64), Stop>) -> PyResult<Told<'_>> {
        match made {
            Ok((files, bytes)) => Ok((files, bytes, "", PyBytes::new(py, b""))),
            Err(Stop::Refused(why, about)) => Ok((0, 0, why, PyBytes::new(py, &about))),
            Err(Stop::Raised(error)) => Err(error),
        }
    }

    #[pyfunction(name = "pack")]
    fn packed(py: Python<'_>, from: PathBuf, to: PathBuf, most: (u64, u64)) -> PyResult<Told<'_>> {
        told(py, py.detach(|| pack(&from, &to, most)))
    }

    #[pyfunction(name = "unpack")]
    fn unpacked<'py>(
        py: Python<'py>,
        file: &Bound<'py, PyAny>,
        to: PathBuf,
        most: (u64, u64),
    ) -> PyResult<Told<'py>> {
        let mut tar = Tar::new(file)?;
        told(py, py.detach(|| Ok((unpack(&mut tar, &to, most)?, 0))))
    }

    #[pyfunction]
    fn safe_path(path: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(is_safe(crate::py::str_of(path)?.as_bytes()))
    }

    #[pyfunction(name = "patch_problem")]
    fn problem(py: Python<'_>, patch: &[u8]) -> Option<(&'static str, String)> {
        py.detach(|| patch_problem(patch))
    }
}
