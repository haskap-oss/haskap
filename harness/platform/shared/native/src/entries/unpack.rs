// harness/platform/shared/native/src/entries/unpack.rs
// Purpose: Places what a checked download holds in an installation, each name and link judged where it lands: nothing is
//   written outside the folder it is unpacked into, whatever an archive's own names and links say. A tar as Python's
//   tarfile does with its "data" filter (applied again once the first folders are left out), or as plain files alone
//   (Windows); a zip; and the files a sandboxed unpacker or an opened disk image gives.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/install.py, and crews/copies.rs (write).

// (Windows makes no link, so what follows them is not used there.)
#![cfg_attr(not(unix), allow(dead_code))]

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::{Path, PathBuf};

use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use super::archive::{Kind, Member, Tar};
use crate::data::below;
use crate::disk::{
    Name, Pattern, bytes_of, inside, joined, open_new, parts, path_of, real, refused_at,
    refused_between, repr, set_mode,
};
use crate::py::{Text, error_of};

// Returns: The refusal of an installation, saying ``why``.
fn refused(why: &str) -> PyErr {
    error_of("harness.runtime.toolchain_install", "InstallError", why)
}

// Returns: What Python's tarfile says of a member its filter does not take.
fn filtered(why: &str) -> PyErr {
    error_of("tarfile", "FilterError", why)
}

// Which members of a download are placed (``only`` those, or what is inside them; none that ``skip`` matches), how many
// of its first folders are left out, and what it is called where one is refused.
struct Chosen {
    strip: usize,
    only: Vec<Vec<u8>>,
    skip: Vec<Pattern>,
    name: String,
}

impl Chosen {
    fn new(strip: usize, only: &[Text], skip: &[String], name: String) -> Self {
        Chosen {
            strip,
            only: only.iter().map(|o| o.as_ref().to_vec()).collect(),
            skip: skip.iter().map(|p| Pattern::new(p)).collect(),
            name,
        }
    }

    fn has(&self, name: &Name) -> bool {
        let end = name.iter().rposition(|b| *b != b'/').map_or(0, |i| i + 1);
        if self.skip.iter().any(|p| p.matches(&name[..end])) {
            return false;
        }
        let named = parts(name);
        self.only.is_empty() || self.only.iter().any(|o| named.starts_with(&parts(o)))
    }

    // Returns: The refusal of member ``name``, which ``is`` ("which is not a plain file inside it").
    fn refuse(&self, name: &Name, is: &str) -> PyErr {
        refused(&format!(
            "refused: {} holds {}, {is}",
            self.name,
            repr(name)
        ))
    }

    // Refuses the member ``left`` when ``path`` (where it goes, or its folder), links followed, is not inside ``root``:
    // an earlier member's link never carries a later one out.
    fn within(&self, root: &Path, path: &Path, left: &[&Name]) -> PyResult<()> {
        if inside(root, path) {
            return Ok(());
        }
        Err(self.refuse(&joined(left), "which a link in it carries out of it"))
    }

    fn found_nothing(&self) -> PyErr {
        let of: Vec<_> = self
            .only
            .iter()
            .map(|o| String::from_utf8_lossy(o))
            .collect();
        let of = if of.is_empty() {
            "its files".into()
        } else {
            of.join(", ")
        };
        refused(&format!("refused: {} holds none of {of}", self.name))
    }
}

const NOT_PLAIN: &str = "which is not a plain file inside it";
const LEADS_OUT: &str = "a link that leads out of it";

// Returns: Whether member ``name`` could not be written on Windows as the plain file or folder it names inside what is
//   unpacked: an absolute path, a drive, "..", a backslash, a colon (a stream), a trailing dot or space, or a device's.
fn not_windows_plain(name: &Name) -> bool {
    let device = |s: &Name| {
        let stem = s.split(|b| *b == b'.').next().unwrap_or_default();
        // (upper(): an "ı" or a "ſ" is no letter of these names, whatever it becomes.)
        let stem = String::from_utf8_lossy(stem).to_uppercase();
        let port = |of: &str| {
            let n = stem.strip_prefix(of).map(str::as_bytes);
            n.is_some_and(|n| n.len() == 1 && n[0].is_ascii_digit())
        };
        ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"].contains(&stem.as_str())
            || port("COM")
            || port("LPT")
    };
    name.starts_with(b"/")
        || name.contains(&b'\\')
        || parts(name).iter().any(|s| {
            *s == b".." || s.contains(&b':') || s.ends_with(b" ") || s.ends_with(b".") || device(s)
        })
}

// Makes folder ``path`` and those above it.
fn make_folder(path: &Path) -> PyResult<()> {
    fs::create_dir_all(path).map_err(|e| refused_at(&e, path))
}

fn make_parent(path: &Path) -> PyResult<()> {
    path.parent().map_or(Ok(()), make_folder)
}

// Errors: Python's shutil.SpecialFileError for a named pipe, which would be waited for without end.
fn no_pipe(path: &Path) -> PyResult<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::FileTypeExt;
        if fs::metadata(path).is_ok_and(|m| m.file_type().is_fifo()) {
            return Python::attach(|py| {
                let class = py.import("shutil")?.getattr("SpecialFileError")?;
                let why = format!("`{}` is a named pipe", path.display());
                Err(PyErr::from_value(class.call1((why,))?))
            });
        }
    }
    let _ = path;
    Ok(())
}

// Copies what file ``from`` holds into ``to``, made or emptied.
fn copy_file(from: &Path, to: &Path) -> PyResult<()> {
    if real(from).ok() == real(to).ok() {
        let [from, to] = [from, to].map(|p| repr(&bytes_of(p.as_os_str())));
        return Err(PyOSError::new_err(format!(
            "{from} and {to} are the same file"
        )));
    }
    no_pipe(from)?;
    no_pipe(to)?;
    let mut source = File::open(from).map_err(|e| refused_at(&e, from))?;
    let mut made = File::create(to).map_err(|e| refused_at(&e, to))?;
    io::copy(&mut source, &mut made).map_err(|e| refused_between(&e, from, Some(to)))?;
    Ok(())
}

// Copies folder ``from`` with all it holds into ``to``, which may be there.
fn copy_folder(from: &Path, to: &Path, depth: usize) -> PyResult<()> {
    let depth = below(depth).map_err(|_| PyOSError::new_err("a folder that holds itself"))?;
    let held: Vec<_> = fs::read_dir(from)
        .and_then(Iterator::collect)
        .map_err(|e| refused_at(&e, from))?;
    make_folder(to)?;
    for one in held {
        let (one, to) = (one.path(), to.join(one.file_name()));
        if one.is_dir() {
            copy_folder(&one, &to, depth)?;
        } else {
            no_pipe(&one)?;
            fs::copy(&one, &to).map_err(|e| refused_between(&e, &one, Some(&to)))?;
        }
    }
    Ok(())
}

fn make_link(to: &Name, at: &Path) -> io::Result<()> {
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(path_of(to), at)
    }
    #[cfg(not(unix))]
    {
        use std::os::windows::fs::{symlink_dir, symlink_file};
        let to = path_of(to);
        let folder = at.parent().is_some_and(|p| p.join(&to).is_dir());
        if folder {
            symlink_dir(to, at)
        } else {
            symlink_file(to, at)
        }
    }
}

// Why a member was not placed: it is passed over (tarfile passes over what is no error to it), or the archive is refused.
enum Halt {
    Pass,
    Raised(PyErr),
}

impl From<PyErr> for Halt {
    fn from(error: PyErr) -> Self {
        Halt::Raised(error)
    }
}

// A member as the filter lets it through: its name, link and mode where it lands. ``linked``: the file a hard link names.
struct Taken {
    member: Member,
    mode: Option<u32>,
    linked: Option<PathBuf>,
}

// A tar unpacked as tarfile's extractall with its "data" filter.
struct Extraction {
    tar: Tar,
    dest: PathBuf,
    // ``dest``, its links followed.
    root: PathBuf,
    chosen: Chosen,
}

// Returns: ``os.path.dirname(path)``.
#[cfg(unix)]
fn above(path: &Name) -> &Name {
    let head = &path[..path.iter().rposition(|b| *b == b'/').map_or(0, |i| i + 1)];
    let end = head.iter().rposition(|b| *b != b'/').map(|i| i + 1);
    end.map_or(head, |end| &head[..end])
}

// Makes folder ``path`` and those above it, as os.makedirs does: one that is there is an error, above it it is not.
#[cfg(unix)]
fn make_folders(path: &Name) -> PyResult<()> {
    // (Its names, the deepest last, from the first that is not there.)
    let mut missing = vec![path];
    loop {
        let (head, last) = (above(missing[missing.len() - 1]), missing.len() - 1);
        if head.is_empty() || head.len() == missing[last].len() || path_of(head).exists() {
            break;
        }
        missing.push(head);
    }
    let deepest = missing.len() - 1;
    for (n, path) in missing.into_iter().rev().enumerate() {
        if n > 0 && (path == b"." || path.ends_with(b"/.")) {
            continue;
        }
        let at = path_of(path);
        match fs::create_dir(&at) {
            Err(e) if n == deepest || e.kind() != io::ErrorKind::AlreadyExists => {
                return Err(refused_at(&e, &at));
            }
            _ => {}
        }
    }
    Ok(())
}

#[cfg(unix)]
impl Extraction {
    // Returns: ``member`` as tarfile.data_filter gives it (None as mode: the system's own).
    // Errors: tarfile's FilterError for an absolute path, a place or a link outside the folder, or a special file.
    fn data_filter(&self, mut member: Member) -> PyResult<(Member, Option<u32>)> {
        use crate::disk::real_below;
        let own = member.name.clone();
        let shown = |path: &Path| repr(&bytes_of(path.as_os_str()));
        let out = |goes: &str, path: &Path| {
            let why = "which is outside the destination";
            filtered(&format!(
                "{} would {goes} {}, {why}",
                repr(&own),
                shown(path)
            ))
        };
        let slashes = own.iter().take_while(|b| **b == b'/').count();
        member.name.drain(..slashes);
        let there = real_below(&self.root, &member.name)?;
        if !there.starts_with(&self.root) {
            return Err(out("be extracted to", &there));
        }
        let mode = match member.kind() {
            Kind::File | Kind::HardLink => {
                let mode = (member.mode & 0o755) as u32;
                Some(
                    if mode & 0o100 == 0 {
                        mode & !0o111
                    } else {
                        mode
                    } | 0o600,
                )
            }
            Kind::Folder | Kind::Link => None,
            Kind::Special | Kind::Unknown => {
                return Err(filtered(&format!("{} is a special file", repr(&own))));
            }
        };
        if matches!(member.kind(), Kind::HardLink | Kind::Link) {
            if member.link.starts_with(b"/") {
                let why = "is a link to an absolute path";
                return Err(filtered(&format!("{} {why}", repr(&own))));
            }
            // (One in place of the folder itself would lead every later member elsewhere.)
            if there == self.root {
                return Err(out("be extracted to", &there));
            }
            member.link = crate::disk::normal(&member.link);
            let mut from = Vec::new();
            if member.kind() == Kind::Link {
                let end = member
                    .name
                    .iter()
                    .rposition(|b| *b != b'/')
                    .map_or(0, |i| i + 1);
                let folder = member.name[..end].iter().rposition(|b| *b == b'/');
                from.extend_from_slice(&member.name[..folder.map_or(0, |i| i + 1)]);
            }
            from.extend_from_slice(&member.link);
            let to = real_below(&self.root, &from)?;
            if !to.starts_with(&self.root) {
                return Err(out("link to", &to));
            }
        }
        Ok((member, mode))
    }

    // Returns: ``member`` where it lands with the first folders left out, None when it is not placed.
    fn keep(&self, member: &Member) -> PyResult<Option<Taken>> {
        if !self.chosen.has(&member.name) {
            return Ok(None);
        }
        let (mut member, mut mode) = self.data_filter(member.clone())?;
        if self.chosen.strip > 0 {
            let named = parts(&member.name);
            if named.len() <= self.chosen.strip {
                return Ok(None);
            }
            member.name = joined(&named[self.chosen.strip..]);
            if member.kind() == Kind::HardLink {
                let to = parts(&member.link);
                member.link = joined(to.get(self.chosen.strip..).unwrap_or_default());
            }
            let folder = mode.is_none();
            (member, mode) = self.data_filter(member)?;
            debug_assert_eq!(folder, mode.is_none());
        }
        Ok(Some(Taken {
            member,
            mode,
            linked: None,
        }))
    }

    fn all(&mut self) -> PyResult<()> {
        let mut folders: Vec<Member> = Vec::new();
        // (By number: a link to what is not there reads all members on the way.)
        for n in 0.. {
            if n == self.tar.members.len() && self.tar.next()?.is_none() {
                break;
            }
            let member = self.tar.members[n].clone();
            let Some(mut taken) = self.keep(&member)? else {
                continue;
            };
            if taken.member.kind() == Kind::HardLink {
                taken.linked = Some(self.dest.join(path_of(&taken.member.link)));
            }
            let folder = taken.member.kind() == Kind::Folder;
            if folder {
                folders.push(member);
            }
            let at = self.at(&taken.member.name);
            match self.place(&taken, &at, !folder, 0) {
                Err(Halt::Raised(error)) => return Err(error),
                Ok(()) | Err(Halt::Pass) => {}
            }
        }
        // A folder's own time last: what was placed in it changed that.
        folders.sort_by(|a, b| b.name.cmp(&a.name));
        for member in folders {
            let Ok(Some(taken)) = self.keep(&member) else {
                continue;
            };
            let at = self.dest.join(path_of(&taken.member.name));
            if fs::symlink_metadata(&at).is_ok_and(|m| m.is_dir()) {
                let _ = set_time(&at, &taken.member)?;
            }
        }
        Ok(())
    }

    // Places ``taken`` at ``at``. ``attributes``: its mode and time too.
    fn place(
        &mut self,
        taken: &Taken,
        at: &Path,
        attributes: bool,
        depth: usize,
    ) -> Result<(), Halt> {
        let depth = below(depth)?;
        let above = above(&bytes_of(at.as_os_str())).to_vec();
        if !above.is_empty() && !path_of(&above).exists() {
            make_folders(&above)?;
        }
        match taken.member.kind() {
            Kind::Folder => match fs::create_dir(at) {
                Err(e) if e.kind() != io::ErrorKind::AlreadyExists || !at.is_dir() => {
                    return Err(refused_at(&e, at).into());
                }
                _ => {}
            },
            Kind::Link | Kind::HardLink => self.link(taken, at, depth)?,
            _ => self.file(&taken.member, at)?,
        }
        if !attributes || taken.member.kind() == Kind::Link {
            return Ok(());
        }
        use std::os::unix::fs::PermissionsExt;
        if let Some(mode) = taken.mode {
            fs::set_permissions(at, fs::Permissions::from_mode(mode)).map_err(|_| Halt::Pass)?;
        }
        set_time(at, &taken.member)?.map_err(|_| Halt::Pass)
    }

    // Returns: Where a member named ``name`` goes, written as Python joins it (its last slashes are no part of it).
    fn at(&self, name: &Name) -> PathBuf {
        let mut at = bytes_of(self.dest.as_os_str());
        if !at.ends_with(b"/") {
            at.push(b'/');
        }
        at.extend_from_slice(name);
        let end = at.iter().rposition(|b| *b != b'/').map_or(0, |i| i + 1);
        path_of(&at[..end])
    }

    fn file(&mut self, member: &Member, at: &Path) -> PyResult<()> {
        let mut made = File::create(at).map_err(|e| refused_at(&e, at))?;
        write(&mut self.tar, member, &mut made, at)
    }

    // Makes the link ``taken`` at ``at``; where that cannot be, a copy of the member it names.
    fn link(&mut self, taken: &Taken, at: &Path, depth: usize) -> Result<(), Halt> {
        let (link, symbolic) = (&taken.member.link, taken.member.kind() == Kind::Link);
        let made = if symbolic {
            let gone = match fs::symlink_metadata(at) {
                Ok(_) => fs::remove_file(at),
                Err(_) => Ok(()),
            };
            gone.and_then(|()| make_link(link, at)).is_ok()
        } else {
            match &taken.linked {
                Some(to) if to.exists() => fs::hard_link(to, at).is_ok(),
                Some(_) => return self.copy_of(taken, at, false, depth),
                None => false,
            }
        };
        if made {
            return Ok(());
        }
        self.copy_of(taken, at, true, depth)
    }

    // Places at ``at`` a copy of the member that link ``taken`` names: a symbolic one any in the archive, a hard one
    //   an earlier. ``failed``: the link was tried and could not be made (then one that names nothing is passed over).
    fn copy_of(
        &mut self,
        taken: &Taken,
        at: &Path,
        failed: bool,
        depth: usize,
    ) -> Result<(), Halt> {
        let own = &taken.member;
        let mut to = own.link.clone();
        let mut before = own.kind() == Kind::HardLink;
        if !before && let Some(end) = own.name.iter().rposition(|b| *b == b'/') {
            let folder = &own.name[..end];
            let end = folder.iter().rposition(|b| *b != b'/').map_or(0, |i| i + 1);
            if end > 0 {
                to = [&folder[..end], &to].join(&b'/');
            }
        }
        self.tar.read_all()?;
        let named = crate::disk::normal(&to);
        let found = self.tar.members.iter().rev().find(|m| {
            if before {
                before = m.offset != own.offset;
                return false;
            }
            crate::disk::normal(&m.name) == named
        });
        let Some(found) = found.cloned() else {
            return Err(if failed {
                Halt::Pass
            } else {
                Halt::Raised(pyo3::exceptions::PyKeyError::new_err(format!(
                    "linkname {} not found",
                    repr(&to)
                )))
            });
        };
        let mut as_link = found.clone();
        as_link.name.clone_from(&own.name);
        let copy = self.keep(&as_link).and_then(|_| self.keep(&found));
        let copy = copy.map_err(|_| {
            filtered(&format!(
                "link {} would be extracted as a copy of {}, which was rejected",
                repr(&own.name),
                repr(&found.name)
            ))
        })?;
        match copy {
            Some(copy) => self.place(&copy, at, true, depth),
            None => Ok(()),
        }
    }
}

// Gives ``at`` the time of ``member``. Errors: Python's own, for a time the system cannot hold.
#[cfg(unix)]
fn set_time(at: &Path, member: &Member) -> PyResult<io::Result<()>> {
    let time = member.time.system()?;
    let times = fs::FileTimes::new().set_accessed(time).set_modified(time);
    Ok(File::open(at).and_then(|f| f.set_times(times)))
}

// Writes the data of ``member`` into ``made``, the file at ``at``.
pub fn write(tar: &mut Tar, member: &Member, made: &mut File, at: &Path) -> PyResult<()> {
    use std::io::{Seek, SeekFrom};
    let failed = |e: io::Error| refused_at(&e, at);
    let mut there = 0;
    tar.data(member, |to, piece| {
        if to != there {
            made.seek(SeekFrom::Start(to)).map_err(failed)?;
        }
        there = to + piece.len() as u64;
        made.write_all(piece).map_err(failed)
    })?;
    member
        .made_long()
        .map_or(Ok(()), |long| made.set_len(long).map_err(failed))
}

// Unpacks the tar in Python's file object ``file`` into ``dest`` (see Extraction).
#[pyfunction]
fn untar(
    file: &Bound<'_, PyAny>,
    dest: PathBuf,
    strip: usize,
    only: Vec<Text>,
    skip: Vec<String>,
    name: String,
) -> PyResult<()> {
    let chosen = Chosen::new(strip, &only, &skip, name);
    let tar = Tar::new(file)?;
    file.py().detach(|| {
        let root = real(&dest).map_err(|e| refused_at(&e, &dest))?;
        let mut all = Extraction {
            tar,
            dest,
            root,
            chosen,
        };
        #[cfg(unix)]
        return all.all();
        #[cfg(not(unix))]
        {
            // (Windows, which makes no link: untar_plain.)
            all.tar.read_all()?;
            Err(refused(&format!(
                "refused: {} is unpacked as plain files here ({}, {})",
                all.chosen.name,
                all.dest.display(),
                all.root.display()
            )))
        }
    })
}

// Returns: Whether any member of the tar in ``file`` is one of ``only``.
#[pyfunction]
fn holds_any(file: &Bound<'_, PyAny>, only: Vec<Text>) -> PyResult<bool> {
    let chosen = Chosen::new(0, &only, &[], String::new());
    let mut tar = Tar::new(file)?;
    file.py().detach(|| {
        tar.read_all()?;
        Ok(tar.members.iter().any(|m| chosen.has(&m.name)))
    })
}

type Parts = Vec<Vec<u8>>;

fn below_of(dest: &Path, parts: &[Vec<u8>]) -> PathBuf {
    let mut at = dest.to_path_buf();
    at.extend(parts.iter().map(|p| path_of(p)));
    at
}

// Unpacks the tar in ``file`` into ``dest``, writing only folders and plain files: a hard link is a copy of the member it
//   names, written earlier inside; a symbolic link one of what it leads to inside the archive, once all else is written.
// Errors: InstallError for a name that is no plain place inside, a link leading out, or any other kind.
#[pyfunction]
fn untar_plain(
    file: &Bound<'_, PyAny>,
    dest: PathBuf,
    strip: usize,
    only: Vec<Text>,
    skip: Vec<String>,
    name: String,
) -> PyResult<()> {
    let chosen = Chosen::new(strip, &only, &skip, name);
    let mut tar = Tar::new(file)?;
    file.py().detach(|| plain(&mut tar, &dest, &chosen))
}

fn plain(tar: &mut Tar, dest: &Path, chosen: &Chosen) -> PyResult<()> {
    make_folder(dest)?;
    let root = real(dest).map_err(|e| refused_at(&e, dest))?;
    let checked = |name: &Name| -> PyResult<Parts> {
        if not_windows_plain(name) {
            return Err(chosen.refuse(name, NOT_PLAIN));
        }
        let named = parts(name).into_iter().skip(chosen.strip);
        Ok(named.map(<[u8]>::to_vec).collect())
    };
    let slices = |p: &Parts| -> Vec<Vec<u8>> { p.clone() };
    let within = |path: &Path, p: &Parts| {
        let named: Vec<&Name> = p.iter().map(Vec::as_slice).collect();
        chosen.within(&root, path, &named)
    };
    let mut written: HashMap<Parts, PathBuf> = HashMap::new();
    let mut links: Vec<(Parts, Parts)> = Vec::new();
    while let Some(member) = tar.next()? {
        if !chosen.has(&member.name) {
            continue;
        }
        let named = checked(&member.name)?;
        if named.is_empty() {
            continue;
        }
        let out = below_of(dest, &named);
        within(out.parent().unwrap_or(dest), &named)?;
        match member.kind() {
            Kind::Folder => make_folder(&out)?,
            Kind::File => {
                make_parent(&out)?;
                let mut made = open_new(&out).map_err(|e| refused_at(&e, &out))?;
                write(tar, &member, &mut made, &out)?;
                let mode = if member.mode & 0o111 != 0 {
                    0o755
                } else {
                    0o644
                };
                set_mode(&made, mode).map_err(|e| refused_at(&e, &out))?;
                written.insert(named, out);
            }
            Kind::HardLink => {
                let to = checked(&member.link)?;
                let Some(from) = written.get(&to) else {
                    let why = "a link to what it does not hold before it";
                    return Err(chosen.refuse(&member.name, why));
                };
                make_parent(&out)?;
                copy_file(from, &out)?;
                written.insert(named, out);
            }
            Kind::Link => {
                // Where it leads, from its own folder, step by step: never above what is unpacked.
                let mut at = slices(&named);
                at.pop();
                let mut out_of = member.link.starts_with(b"/");
                for step in member.link.split(|b| *b == b'/') {
                    match step {
                        b".." => out_of |= at.pop().is_none(),
                        b"" | b"." => {}
                        step => at.push(step.to_vec()),
                    }
                }
                if out_of || at.is_empty() {
                    return Err(chosen.refuse(&member.name, LEADS_OUT));
                }
                links.push((named, at));
            }
            Kind::Special | Kind::Unknown => {
                return Err(chosen.refuse(&member.name, NOT_PLAIN));
            }
        }
    }
    // Each link as a copy of what it leads to (a link to a link followed); one that leads to nothing here is left out.
    for _ in 0..links.len() {
        let before = links.len();
        let mut left = Vec::new();
        for (named, to) in links {
            let from = below_of(dest, &to);
            if !written.contains_key(&to) && !(from.is_dir() && inside(&root, &from)) {
                left.push((named, to));
                continue;
            }
            let out = below_of(dest, &named);
            within(out.parent().unwrap_or(dest), &named)?;
            make_parent(&out)?;
            if from.is_dir() {
                copy_folder(&from, &out, 0)?;
            } else {
                copy_file(&from, &out)?;
                written.insert(named, out);
            }
        }
        links = left;
        if links.len() == before {
            break;
        }
    }
    Ok(())
}

// A member of a zip: Python's own ZipInfo, its name, and the kind and permissions its maker's system gave it.
struct Zipped {
    info: Py<PyAny>,
    name: Vec<u8>,
    mode: u32,
    folder: bool,
}

// Writes what Python's file object ``from`` reads into ``to``, the file at ``at``.
fn pour(from: &Bound<'_, PyAny>, to: &mut File, at: &Path) -> PyResult<()> {
    let py = from.py();
    loop {
        let piece = from
            .call_method1("read", (256 * 1024,))?
            .cast_into::<PyBytes>()?;
        let bytes = piece.as_bytes();
        if bytes.is_empty() {
            return Ok(());
        }
        py.detach(|| to.write_all(bytes))
            .map_err(|e| refused_at(&e, at))?;
    }
}

// Unpacks the open zip ``zip`` (a zipfile.ZipFile) into ``dest``: folders, plain files (that may be run where they are
//   marked so), and links that lead to a place inside, made last. ``windows``: a name Windows would read as another is
//   refused too.
// Errors: InstallError naming the first member that is refused, before anything is written.
#[pyfunction]
#[pyo3(signature = (zip, dest, strip, only, skip, name, windows))]
fn unzip(
    zip: &Bound<'_, PyAny>,
    dest: PathBuf,
    strip: usize,
    only: Vec<Text>,
    skip: Vec<String>,
    name: String,
    windows: bool,
) -> PyResult<()> {
    let py = zip.py();
    let chosen = Chosen::new(strip, &only, &skip, name);
    make_folder(&dest)?;
    let root = real(&dest).map_err(|e| refused_at(&e, &dest))?;
    let mut members = Vec::new();
    for info in zip.call_method0("infolist")?.try_iter()? {
        let info = info?;
        let name: Text = info.getattr("filename")?.extract()?;
        if chosen.has(name.as_ref()) {
            let given: u64 = info.getattr("external_attr")?.extract()?;
            members.push(Zipped {
                name: name.as_ref().to_vec(),
                mode: (given >> 16) as u32,
                folder: info.call_method0("is_dir")?.is_truthy()?,
                info: info.unbind(),
            });
        }
    }
    if !chosen.only.is_empty() && members.is_empty() {
        return Err(chosen.found_nothing());
    }
    let left_of = |name: &Name| -> Parts {
        let named = parts(name).into_iter().skip(strip);
        named.map(<[u8]>::to_vec).collect()
    };
    let is_link = |m: &Zipped| m.mode & 0o170_000 == 0o120_000;
    let mut links: Vec<(Parts, Vec<u8>)> = Vec::new();
    for m in &members {
        if windows && not_windows_plain(&m.name) {
            return Err(chosen.refuse(&m.name, NOT_PLAIN));
        }
        let leads_out = m.name.starts_with(b"/") || parts(&m.name).contains(&&b".."[..]);
        if is_link(m) && !leads_out {
            let left = left_of(&m.name);
            let read = zip
                .call_method1("read", (&m.info,))?
                .cast_into::<PyBytes>()?;
            let to = String::from_utf8_lossy(read.as_bytes()).into_owned();
            // How deep under what is unpacked it leads, step by step: never above it.
            let (mut depth, mut out_of) = (left.len() as i64 - 1, left.is_empty());
            for step in to.split('/') {
                depth += match step {
                    ".." => -1,
                    "" | "." => 0,
                    _ => 1,
                };
                out_of |= depth < 0;
            }
            if to.is_empty() || to.starts_with('/') || out_of {
                return Err(chosen.refuse(&m.name, LEADS_OUT));
            }
            links.push((left, to.into_bytes()));
        } else if leads_out || ![0, 0o100_000, 0o040_000].contains(&(m.mode & 0o170_000)) {
            return Err(chosen.refuse(&m.name, NOT_PLAIN));
        }
    }
    let within = |path: &Path, left: &Parts| {
        let named: Vec<&Name> = left.iter().map(Vec::as_slice).collect();
        chosen.within(&root, path, &named)
    };
    for m in members.iter().filter(|m| !is_link(m)) {
        let left = left_of(&m.name);
        if left.is_empty() {
            continue;
        }
        let out = below_of(&dest, &left);
        if m.folder {
            within(&out, &left)?;
            make_folder(&out)?;
            continue;
        }
        within(out.parent().unwrap_or(&dest), &left)?;
        make_parent(&out)?;
        let from = zip.call_method1("open", (&m.info,))?;
        let mut made = open_new(&out).map_err(|e| refused_at(&e, &out))?;
        pour(&from, &mut made, &out)?;
        from.call_method0("close")?;
        let mode = if m.mode & 0o111 != 0 { 0o755 } else { 0o644 };
        set_mode(&made, mode).map_err(|e| refused_at(&e, &out))?;
    }
    py.detach(|| {
        for (left, to) in &links {
            let named = || joined(&left.iter().map(Vec::as_slice).collect::<Vec<_>>());
            let out = below_of(&dest, left);
            let above = out.parent().unwrap_or(&dest);
            within(above, left)?;
            make_folder(above)?;
            within(above, left)?;
            if fs::symlink_metadata(&out).is_ok() {
                let twice = format!("refused: {} holds {} twice", chosen.name, repr(&named()));
                return Err(refused(&twice));
            }
            // Where it leads from the folder it is really made in (an earlier link followed).
            let from = real(above).map_err(|e| refused_at(&e, above))?;
            if !inside(&root, &from.join(path_of(to))) {
                return Err(chosen.refuse(&named(), LEADS_OUT));
            }
            make_link(to, &out).map_err(|e| refused_between(&e, &path_of(to), Some(&out)))?;
        }
        // Each link, once all are made, still leads inside (a later one never turns it out).
        for (left, _) in &links {
            if !inside(&root, &below_of(&dest, left)) {
                let named: Vec<&Name> = left.iter().map(Vec::as_slice).collect();
                return Err(chosen.refuse(&joined(&named), LEADS_OUT));
            }
        }
        Ok(())
    })
}

// Every folder below ``top`` and itself, each with its folders' and its files' names, as os.walk gives them (one that
// cannot be listed is passed over, a link to a folder is among its folders and not followed).
struct Walked {
    // The folder's own path below ``top``, in parts.
    at: Parts,
    folders: Vec<Vec<u8>>,
    files: Vec<Vec<u8>>,
}

fn walk(top: &Path, mut each: impl FnMut(&Walked) -> PyResult<()>) -> PyResult<()> {
    let mut left: Vec<Parts> = vec![Vec::new()];
    while let Some(at) = left.pop() {
        let Ok(held) =
            fs::read_dir(below_of(top, &at)).and_then(Iterator::collect::<Result<Vec<_>, _>>)
        else {
            continue;
        };
        let (folders, files): (Vec<_>, Vec<_>) = held.iter().partition(|e| e.path().is_dir());
        let names = |of: Vec<&fs::DirEntry>| of.iter().map(|e| bytes_of(&e.file_name())).collect();
        let here = Walked {
            at,
            folders: names(folders),
            files: names(files),
        };
        each(&here)?;
        for name in here.folders.iter().rev() {
            let mut below = here.at.clone();
            below.push(name.clone());
            let link = fs::symlink_metadata(below_of(top, &below)).map(|m| m.is_symlink());
            if !link.unwrap_or(true) {
                left.push(below);
            }
        }
    }
    Ok(())
}

// Returns: Whether ``path`` is a link, on Windows any of its kinds (a junction too).
fn is_any_link(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|m| {
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            if m.file_attributes() & 0x400 != 0 {
                return true;
            }
        }
        m.is_symlink()
    })
}

// Copies each plain file below ``out`` (what a sandboxed unpacker wrote) into ``target``: a copy, never its own file.
// Errors: InstallError for a name that is no plain path inside it, a link, or when none is one of ``only``.
#[pyfunction]
fn place_unpacked(
    py: Python<'_>,
    out: PathBuf,
    target: PathBuf,
    strip: usize,
    only: Vec<Text>,
    skip: Vec<String>,
    name: String,
) -> PyResult<()> {
    let chosen = Chosen::new(strip, &only, &skip, name);
    let mut copied = false;
    py.detach(|| {
        walk(&out, |here| {
            let folder = below_of(&out, &here.at);
            for name in here.folders.iter().chain(&here.files) {
                if is_any_link(&folder.join(path_of(name))) {
                    return Err(chosen.refuse(name, "which is a link"));
                }
            }
            for name in &here.files {
                let mut named: Vec<&Name> = here.at.iter().map(Vec::as_slice).collect();
                named.push(name);
                let whole = joined(&named);
                if not_windows_plain(&whole) {
                    return Err(chosen.refuse(&whole, NOT_PLAIN));
                }
                if !chosen.has(&whole) || named.len() <= strip {
                    continue;
                }
                let to = named[strip..]
                    .iter()
                    .fold(target.clone(), |at, p| at.join(path_of(p)));
                make_parent(&to)?;
                copy_file(&folder.join(path_of(name)), &to)?;
                copied = true;
            }
            Ok(())
        })
    })?;
    if copied {
        Ok(())
    } else {
        Err(chosen.found_nothing())
    }
}

// Copies each file of the opened disk image at ``mount`` into ``target``, with its permission to run; an app's own
//   links are made again as they are.
// Errors: InstallError for a link leading out of what is copied, a special file, or when none is one of ``only``.
#[pyfunction]
fn place_mounted(
    py: Python<'_>,
    mount: PathBuf,
    target: PathBuf,
    strip: usize,
    only: Vec<Text>,
    skip: Vec<String>,
    name: String,
) -> PyResult<()> {
    let chosen = Chosen::new(strip, &only, &skip, name);
    let mut copied = false;
    py.detach(|| {
        walk(&mount, |here| {
            for name in here.folders.iter().chain(&here.files) {
                let mut named: Vec<&Name> = here.at.iter().map(Vec::as_slice).collect();
                named.push(name);
                let whole = joined(&named);
                if !chosen.has(&whole) || named.len() <= strip {
                    continue;
                }
                let from = below_of(&mount, &here.at).join(path_of(name));
                let to = named[strip..]
                    .iter()
                    .fold(target.clone(), |at, p| at.join(path_of(p)));
                let is = fs::symlink_metadata(&from).map_err(|e| refused_at(&e, &from))?;
                if is.is_symlink() {
                    let link = fs::read_link(&from).map_err(|e| refused_at(&e, &from))?;
                    let link = bytes_of(link.as_os_str());
                    let up = parts(&link).iter().filter(|p| **p == b"..").count();
                    if link.starts_with(b"/") || up > named.len() - strip - 1 {
                        return Err(chosen.refuse(&whole, "a link leading out of it"));
                    }
                    make_parent(&to)?;
                    make_link(&link, &to)
                        .map_err(|e| refused_between(&e, &path_of(&link), Some(&to)))?;
                } else if is.is_file() {
                    make_parent(&to)?;
                    copy_file(&from, &to)?;
                    #[cfg(unix)]
                    {
                        use std::os::unix::fs::PermissionsExt;
                        let mode = if is.permissions().mode() & 0o111 != 0 {
                            0o755
                        } else {
                            0o644
                        };
                        fs::set_permissions(&to, fs::Permissions::from_mode(mode))
                            .map_err(|e| refused_at(&e, &to))?;
                    }
                    copied = true;
                } else if !is.is_dir() {
                    return Err(chosen.refuse(&whole, "which is no plain file"));
                }
            }
            Ok(())
        })
    })?;
    if copied {
        Ok(())
    } else {
        Err(chosen.found_nothing())
    }
}

#[pyfunction]
fn wanted(name: Text, only: Vec<Text>, skip: Vec<String>) -> bool {
    Chosen::new(0, &only, &skip, String::new()).has(name.as_ref())
}

#[pyfunction(name = "not_windows_plain")]
fn is_not_windows_plain(name: Text) -> bool {
    not_windows_plain(name.as_ref())
}

// Returns: The allocated bytes under ``path`` (on Windows, which gives no allocation, the files' sizes): each file
//   once, however many names it has there; links not followed, what cannot be read counted as nothing.
#[pyfunction]
fn tree_bytes(py: Python<'_>, path: PathBuf) -> u64 {
    py.detach(|| {
        let mut seen = std::collections::HashSet::new();
        let (mut total, mut left) = (0u64, vec![path]);
        while let Some(at) = left.pop() {
            let Some((own, size, folder)) = weighed(&at) else {
                continue;
            };
            if !seen.insert(own) {
                continue;
            }
            total += size;
            if folder && let Ok(held) = fs::read_dir(&at) {
                left.extend(held.flatten().map(|e| e.path()));
            }
        }
        total
    })
}

// Returns: (which file ``at`` is on its disk, the bytes it takes there, whether it is a folder), None when it cannot be
//   looked at.
#[cfg(unix)]
fn weighed(at: &Path) -> Option<((u64, u128), u64, bool)> {
    use std::os::unix::fs::MetadataExt;
    let is = fs::symlink_metadata(at).ok()?;
    Some(((is.dev(), is.ino().into()), is.blocks() * 512, is.is_dir()))
}

#[cfg(not(unix))]
fn weighed(at: &Path) -> Option<((u64, u128), u64, bool)> {
    let is = fs::symlink_metadata(at).ok()?;
    // (Python knows a file by its number there; Rust's own library does not yet.)
    let own = Python::attach(|py| {
        let is = py.import("os")?.call_method1("lstat", (at.as_os_str(),))?;
        Ok::<_, PyErr>((
            is.getattr("st_dev")?.extract()?,
            is.getattr("st_ino")?.extract()?,
        ))
    });
    let size = if is.is_dir() { 0 } else { is.len() };
    Some((own.ok()?, size, is.is_dir()))
}

// What harness/entries/install.py calls.
#[pymodule(name = "unpack")]
pub mod part {
    #[pymodule_export]
    use super::{
        holds_any, is_not_windows_plain, place_mounted, place_unpacked, tree_bytes, untar,
        untar_plain, unzip, wanted,
    };
}
