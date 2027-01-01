// harness/platform/shared/native/src/runtime/person_places.rs
// Purpose: Which places hold a person's sign-ins and history here and now, what links in them lead to, and which programs
//   that lie in one stay usable: what a project's tests and installs may not read. Worked out anew for every start.
// Used by: lib.rs (harness/runtime/person_places.py, which has the lists and the reasons).

use std::borrow::Cow;
use std::collections::{HashMap, HashSet, VecDeque};
use std::ffi::OsString;
use std::fs::{self, DirEntry};
use std::io::{self, Read};
use std::path::{Component, MAIN_SEPARATOR, Path, PathBuf};

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::chars;
use crate::disk::{self, Name, Pattern, path_of};

const SEP: u8 = MAIN_SEPARATOR as u8;
const LIST_SEP: u8 = if cfg!(windows) { b';' } else { b':' };

// What makes a folder one of a program: with one of these in it.
const INSTALLED: [&str; 4] = [
    "pyvenv.cfg",
    "package.json",
    "pyproject.toml",
    "node_modules",
];
// What a program in a "bin" needs beside it.
const BESIDE: [&str; 7] = [
    "lib",
    "lib64",
    "libexec",
    "share",
    "resources",
    "codex-resources",
    "codex-path",
];
const BINS: [&str; 3] = ["bin", ".bin", "Scripts"];
// Folders of the system's own programs: nothing there leads into a home.
const SYSTEM_BINS: [&str; 5] = ["/usr/bin", "/bin", "/usr/sbin", "/sbin", "/usr/games"];
// What makes a folder a project's: with one of these in it.
const PROJECT: [&str; 8] = [
    ".git",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "Makefile",
    "setup.py",
    "requirements.txt",
];
// Where a link of a closed place leads to nothing of the person's alone.
const SYSTEM: [&str; 11] = [
    "/usr/", "/bin/", "/sbin/", "/lib", "/etc/", "/opt/", "/nix/", "/snap/", "/dev/", "/proc/",
    "/sys/",
];
// Folders of installed packages: their links lead to a store that a project's own environment shares (uv's
// --link-mode symlink).
const PACKAGES: [&str; 2] = ["site-packages", "node_modules"];
// At how many names of a closed place links are looked for, those at its top first and then folder by folder down: an
// agent's old conversations are thousands of files, and this is done before every start.
const LINKS_AT_MOST: usize = 600;

// Returns: The bytes of ``path``.
fn raw(path: &Path) -> &Name {
    path.as_os_str().as_encoded_bytes()
}

// Returns: Whether ``path`` lies in folder ``top``, by their names.
fn is_in(path: &Path, top: &Path) -> bool {
    let (path, top) = (raw(path), raw(top));
    path.len() > top.len() && path.starts_with(top) && path[top.len()] == SEP
}

// Returns: The folder of ``path`` and its name there (os.path.split on Linux and macOS).
fn split(path: &Name) -> (&Name, &Name) {
    let cut = path.iter().rposition(|b| *b == b'/').map_or(0, |i| i + 1);
    let (folder, name) = path.split_at(cut);
    let bare = folder.iter().rposition(|b| *b != b'/');
    (bare.map_or(folder, |i| &folder[..=i]), name)
}

// Returns: The folder a path without links is in ("/" for itself).
fn above(real: &Path) -> &Path {
    real.parent().unwrap_or(real)
}

// Returns: ``path`` as str(Path(path)) has it.
fn plain(path: &Path) -> PathBuf {
    let out: PathBuf = path.components().collect();
    let text = raw(path);
    if cfg!(unix) && text.starts_with(b"//") && !text.starts_with(b"///") {
        // (Two slashes at the start are no root of Linux's to Python.)
        return path_of(&[b"/", raw(&out)].concat());
    }
    out
}

// Returns: ``path`` with a "~" at its start as ``home``, as the programs that read such a variable have it.
fn at_home<'a>(path: &'a Name, home: &Name) -> Cow<'a, Name> {
    if path == b"~" || path.starts_with(b"~/") {
        return [home, &path[1..]].concat().into();
    }
    path.into()
}

// Keeps no text twice, in the order they came.
#[derive(Default)]
struct Once {
    seen: HashSet<PathBuf>,
    all: Vec<PathBuf>,
}

impl Once {
    fn add(&mut self, path: PathBuf) {
        if self.seen.insert(path.clone()) {
            self.all.push(path);
        }
    }
}

// The file system as it is found during one call: where each link leads and what a folder holds, asked once.
#[derive(Default)]
struct Found {
    reals: HashMap<PathBuf, PathBuf>,
    #[cfg(unix)]
    links: HashMap<PathBuf, Option<PathBuf>>,
    names: HashMap<PathBuf, Vec<OsString>>,
}

impl Found {
    // Returns: ``path`` with every link in it followed (os.path.realpath).
    fn real(&mut self, path: &Path) -> PathBuf {
        if let Some(real) = self.reals.get(path) {
            return real.clone();
        }
        #[cfg(unix)]
        let real = std::path::absolute(path).and_then(|whole| {
            crate::paths::followed_by(&whole, |here| {
                if let Some(to) = self.links.get(here) {
                    return Ok(to.clone());
                }
                let is_link = fs::symlink_metadata(here).is_ok_and(|m| m.is_symlink());
                // (One taken away since is none.)
                let to = is_link.then(|| fs::read_link(here).ok()).flatten();
                self.links.insert(here.into(), to.clone());
                Ok(to)
            })
        });
        #[cfg(not(unix))]
        let real = disk::real(path);
        let real = real.unwrap_or_else(|_| path.into());
        self.reals.insert(path.into(), real.clone());
        real
    }

    // Returns: The names in ``folder``, none where it cannot be read.
    fn names(&mut self, folder: &Path) -> &[OsString] {
        self.names.entry(folder.into()).or_insert_with(|| {
            let all = fs::read_dir(folder).and_then(Iterator::collect::<io::Result<Vec<_>>>);
            let all = all.unwrap_or_default();
            all.iter().map(DirEntry::file_name).collect()
        })
    }

    // Returns: The places ``pattern`` names under ``top``: one that is not there too (what is made there later is closed
    //   as well), with "*" those that are there, and the name without it.
    fn under(&mut self, top: &Path, pattern: &str) -> Vec<PathBuf> {
        let path = plain(&top.join(pattern));
        let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
        if !name.contains('*') {
            return vec![path];
        }
        let (folder, wanted) = (above(&path), Pattern::new(name));
        let there = self.names(folder).iter();
        let mut out: Vec<PathBuf> = there
            .filter(|n| wanted.matches(n.as_encoded_bytes()))
            .map(|n| folder.join(n))
            .collect();
        let bare = name.trim_end_matches('*');
        if !bare.contains('*') && !bare.trim_matches(['.', '-', '_']).is_empty() {
            out.push(folder.join(bare));
        }
        out
    }

    // Returns: Whether closing ``path``, which a variable names, would close more than an account's own: the home itself
    //   or a folder above it, a folder at the top of the disk, a device ($HISTFILE may be /dev/null), or a path that is
    //   not a full one.
    fn is_too_wide(&mut self, path: &Path, homes: &[PathBuf]) -> bool {
        if !path.is_absolute() {
            return true;
        }
        let real = self.real(path);
        let names = real.components();
        let deep = names.filter(|c| matches!(c, Component::Normal(_))).count();
        deep < 2
            || raw(&real).starts_with(b"/dev/")
            || homes.iter().any(|h| *h == real || is_in(h, &real))
    }

    // Returns: Those of ``closed`` that are folders, links resolved. ("/" is none: a place that links to it closes nothing, and
    //   no program lies beside a sign-in because of it.)
    fn folders<'a>(&mut self, closed: impl Iterator<Item = &'a Path>) -> HashSet<PathBuf> {
        let reals: HashSet<PathBuf> = closed.map(|p| self.real(p)).collect();
        reals
            .into_iter()
            .filter(|r| r.parent().is_some() && r.is_dir())
            .collect()
    }
}

// Returns: The one of the closed folders ``hide`` that the resolved path ``real`` lies in, the deepest.
fn place<'a>(real: &Path, hide: &'a HashSet<PathBuf>) -> Option<&'a Path> {
    let mut folders = real.ancestors().skip(1);
    folders.find_map(|f| hide.get(f)).map(PathBuf::as_path)
}

// Returns: Whether ``path`` is one of a folder's names in which ``marks`` are, whatever they are.
fn has(folder: &Path, marks: &[&str]) -> bool {
    let mut marks = marks.iter();
    marks.any(|m| fs::symlink_metadata(folder.join(m)).is_ok())
}

// Returns: The topmost project ``folder`` is in or is, below every one of ``homes``, by ``marks``: agents write in projects
//   and in their copies, so what a folder of PATH there holds counts for nothing.
fn project_of(folder: &Path, is_home: impl Fn(&Path) -> bool, marks: &[&str]) -> Option<PathBuf> {
    let way = folder.ancestors();
    let way = way.take_while(|f| f.parent().is_some() && !is_home(f));
    let of_packages = |f: &Path| {
        f.file_name()
            .is_some_and(|n| chars::has(n.as_encoded_bytes(), "node_modules"))
    };
    way.filter(|f| of_packages(f) || has(f, marks))
        .last()
        .map(Path::to_path_buf)
}

// Returns: Whether the person may start file ``path``.
fn may_start(path: &Path) -> bool {
    #[cfg(unix)]
    return rustix::fs::access(path, rustix::fs::Access::EXEC_OK).is_ok();
    #[cfg(not(unix))]
    path.is_file()
}

// Returns: The first ``most`` bytes of plain file ``path`` (or what it links to), none when it cannot be read. (A pipe put
//   there meanwhile is not waited for.)
fn beginning(path: &Path, most: u64) -> Option<Vec<u8>> {
    let mut how = fs::OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut how, libc::O_NONBLOCK);
    let file = how.open(path).ok()?;
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    let mut out = Vec::new();
    file.take(most).read_to_end(&mut out).ok()?;
    Some(out)
}

// Returns: Whether the file ``path`` can be started and is a program by its first bytes (a file of settings may have the
//   mode of one).
fn is_program(path: &Path) -> bool {
    may_start(path)
        && beginning(path, 4).is_some_and(|b| b.starts_with(b"#!") || b.starts_with(b"\x7fELF"))
}

// Returns: Whether ``entry`` (or what it links to) is a file that its owner may start.
fn runs(entry: &DirEntry) -> bool {
    let Ok(about) = fs::metadata(entry.path()) else {
        return false;
    };
    #[cfg(unix)]
    let may = std::os::unix::fs::MetadataExt::mode(&about) & 0o100 != 0;
    #[cfg(not(unix))]
    let may = true;
    may && about.is_file()
}

fn is_link(entry: &DirEntry) -> bool {
    entry.file_type().is_ok_and(|t| t.is_symlink())
}

// A folder of PATH that counts, links resolved, with what the names in it lead to.
type OnPath = (PathBuf, Vec<PathBuf>);

impl Found {
    // Returns: What a name on PATH leads to, links resolved: itself, and the program its "#!" line names (that as it is
    //   written and as it resolves: an environment's python is a link out of it).
    fn led_to(&mut self, entry: &DirEntry) -> Vec<PathBuf> {
        let mut real = entry.path();
        if is_link(entry) {
            real = self.real(&real);
        }
        let first = if runs(entry) {
            beginning(&real, 512)
        } else {
            None
        };
        let mut out = vec![real];
        let line = first
            .as_deref()
            .and_then(|f| f.split(|b| *b == b'\n').next());
        let asked = line.and_then(|l| l.strip_prefix(b"#!")).unwrap_or(b"");
        // (What bytes.split() takes as space.)
        let mut words = asked.split(|b| b.is_ascii_whitespace() || *b == b'\x0b');
        let word = words.find(|w| !w.is_empty()).unwrap_or(b"");
        if word.starts_with(b"/") && !word.starts_with(b"/usr/") && !word.starts_with(b"/bin/") {
            let (folder, name) = split(word);
            let folder = self.real(&path_of(folder));
            out.extend([folder.join(path_of(name)), self.real(&path_of(word))]);
        }
        out
    }

    // Returns: The folders of ``path`` (a PATH) that count, each with what the names in it lead to (led_to).
    // An agent may write in ``theirs``, in every project and its copies, and in the temporary folders, so a folder of PATH
    //   there counts for nothing: not in Haskap's own folders either, nor in a project or an environment (pyvenv.cfg), but
    //   for one in a closed place, where a tool is a project itself (~/.hermes/hermes-agent): opens says what that one
    //   opens.
    fn on_path(&mut self, path: &Name, theirs: &[PathBuf]) -> Vec<OnPath> {
        let (mut seen, mut out) = (HashSet::new(), Vec::new());
        for d in path.split(|b| *b == LIST_SEP) {
            if !d.starts_with(b"/") || !seen.insert(d) {
                continue;
            }
            let folder = self.real(&path_of(d));
            let is_system = SYSTEM_BINS.iter().any(|s| folder == Path::new(s));
            if is_system || theirs.iter().any(|t| folder == *t || is_in(&folder, t)) {
                continue;
            }
            let all = fs::read_dir(&folder).and_then(Iterator::collect::<io::Result<Vec<_>>>);
            let all = all.unwrap_or_default();
            let led = all.iter().flat_map(|e| self.led_to(e)).collect();
            out.push((folder, led));
        }
        out
    }

    // Returns: What links in ``closed`` places lead to (a sign-in kept in a folder of dotfiles, a browser's folder on
    //   another disk): closed too, since it can be read where it is. A folder only from an account's place (true): what an
    //   agent's leads to is a skill or a project; and what is linked in it as well.
    // Left out: what is the system's, or in ``project`` (the whole one: closing a file keeps the folders above it from
    //   being listed); texts (*.md), which are an agent's instructions and often a file of another project; what is linked
    //   in installed packages and environments; and programs. In an account's place a file is a program only when it is one
    //   of ``started`` (what PATH leads to): a script that sets keys looks like one too.
    fn linked(
        &mut self,
        closed: &[(PathBuf, bool)],
        project: &Path,
        started: &HashSet<PathBuf>,
        homes: &[PathBuf],
    ) -> Vec<PathBuf> {
        let mut wide = homes.to_vec();
        wide.push(project.into());
        let (mut at, mut tops) = (HashMap::new(), Vec::<(PathBuf, bool)>::new());
        for (place, account) in closed {
            let real = self.real(place);
            let i = *at.entry(real.clone()).or_insert(tops.len());
            match tops.get_mut(i) {
                Some(top) => top.1 |= account,
                None => tops.push((real, *account)),
            }
        }
        let mut out = Once::default();
        for (top, account) in tops {
            let (mut inside, mut seen) = (vec![top.clone()], 0);
            let mut folders = VecDeque::from([top]);
            while let Some(folder) = folders.pop_front().filter(|_| seen < LINKS_AT_MOST) {
                let all = fs::read_dir(&folder).and_then(Iterator::collect::<io::Result<Vec<_>>>);
                let Ok(all) = all else {
                    continue;
                };
                seen += all.len();
                if all.iter().any(|e| e.file_name() == "pyvenv.cfg") {
                    continue;
                }
                for e in all {
                    if PACKAGES.iter().any(|p| e.file_name() == *p) {
                        continue;
                    }
                    let path = e.path();
                    if !is_link(&e) {
                        if e.file_type().is_ok_and(|t| t.is_dir()) {
                            folders.push_back(path);
                        }
                        continue;
                    }
                    let real = self.real(&path);
                    if SYSTEM.iter().any(|s| raw(&real).starts_with(s.as_bytes()))
                        || is_in(&real, project)
                        || inside.iter().any(|t| is_in(&real, t))
                        || shows_home(&path, &real, homes)
                    {
                        continue;
                    }
                    if real.is_file() {
                        let usable = (!account || started.contains(&real)) && is_program(&real);
                        if !raw(&real).ends_with(b".md") && !usable {
                            out.add(real);
                        }
                    } else if account && real.is_dir() && !self.is_too_wide(&real, &wide) {
                        out.add(real.clone());
                        folders.push_back(real.clone());
                        inside.push(real);
                    }
                }
            }
        }
        out.all
    }

    // Returns: What of the closed folders ``hide`` stays readable, so that the programs in them go on working: for each
    //   program that the folders of PATH ``opened`` and ``started`` (opens) have, what a link or a "#!" line there leads to,
    //   and the Python of the environment in ``cwd``. Paths with their links resolved, none of them a closed place itself.
    // A link of the environment in ``cwd`` counts only when it leads to a Python that is installed.
    fn programs(
        &mut self,
        hide: &HashSet<PathBuf>,
        opened: Vec<PathBuf>,
        started: Vec<PathBuf>,
        cwd: &Path,
    ) -> Vec<PathBuf> {
        let mut out = Once::default();
        opened.into_iter().for_each(|f| out.add(f));
        let mut programs = Once::default();
        started.into_iter().for_each(|p| programs.add(p));
        for real in programs.all {
            if let Some(at) = place(&real, hide).filter(|_| is_program(&real)) {
                folder_of(&real, at).into_iter().for_each(|f| out.add(f));
            }
        }
        for name in [".venv", "venv"] {
            let real = self.real(&cwd.join(name).join("bin").join("python"));
            let top = above(above(&real)).to_path_buf();
            let Some(at) = place(&real, hide) else {
                continue;
            };
            let of_python = |n: &OsString| n.as_encoded_bytes().starts_with(b"python3");
            if *above(&real) == top.join("bin")
                && top != at
                && is_program(&real)
                && is_python(split(raw(&real)).1)
                && self.names(&top.join("lib")).iter().any(of_python)
            {
                let parts = ["bin", "lib", "pyvenv.cfg"].map(|n| top.join(n));
                let parts = parts.into_iter().filter(|p| p.exists());
                parts.for_each(|p| out.add(p));
            }
        }
        out.all.retain(|p| !hide.contains(p));
        out.all
    }
}

// Returns: Whether ``name`` is a Python's: python, python3 or python3.<number>.
fn is_python(name: &Name) -> bool {
    let Some(rest) = name.strip_prefix(b"python") else {
        return false;
    };
    let Some(minor) = rest.strip_prefix(b"3.") else {
        return rest.is_empty() || rest == b"3";
    };
    !minor.is_empty() && chars::each(minor).all(|(_, c)| chars::is_digit(c))
}

// What of the closed folders ``hide`` the folders of PATH ``found`` (on_path) open.
// Returns: (the folders of PATH that lie in one, the programs led to that count).
fn opens(
    hide: &HashSet<PathBuf>,
    homes: &[PathBuf],
    found: &[OnPath],
) -> (Vec<PathBuf>, Vec<PathBuf>) {
    let (mut folders, mut started) = (Vec::new(), Vec::new());
    let is_home = |f: &Path| hide.contains(f) || homes.iter().any(|h| h == f);
    for (folder, led) in found {
        let inside = hide.contains(folder) || place(folder, hide).is_some();
        let mut project = project_of(folder, is_home, &PROJECT);
        if project.is_none() && above(folder).join("pyvenv.cfg").exists() {
            project = Some(above(folder).into());
        }
        if project.is_some() && !inside {
            continue;
        }
        if inside && !hide.contains(folder) {
            folders.push(folder.clone());
        }
        let counts = |real: &&PathBuf| project.as_ref().is_none_or(|p| is_in(real, p));
        started.extend(led.iter().filter(counts).cloned());
    }
    (folders, started)
}

// Returns: Whether the link ``path`` shows a place of the home by its own name there, as a program packed as a snap has it
//   (~/snap/<name>/current/Documents -> ~/Documents): no place of that program's.
fn shows_home(path: &Path, real: &Path, homes: &[PathBuf]) -> bool {
    let to = fs::read_link(path).map(|to| path_of(&disk::normal(raw(&above(path).join(to)))));
    let to = to.unwrap_or_else(|_| real.into());
    let shown = |p: &Path, h: &PathBuf| is_in(p, h) && raw(path).ends_with(&raw(p)[raw(h).len()..]);
    homes.iter().any(|h| shown(real, h) || shown(&to, h))
}

// Returns: What the program ``real`` in the closed place ``at`` needs: the topmost folder on the way to it that is an
//   installation (INSTALLED); else its "bin" with what is beside that; else the file alone.
fn folder_of(real: &Path, at: &Path) -> Vec<PathBuf> {
    let parent = above(real);
    let way: Vec<&Path> = parent.ancestors().take_while(|f| *f != at).collect();
    let is_one = |f: &&&Path| INSTALLED.iter().any(|m| f.join(m).exists());
    if let Some(one) = way.iter().rev().find(is_one) {
        return vec![one.to_path_buf()];
    }
    let in_bin = parent
        .file_name()
        .is_some_and(|n| BINS.iter().any(|b| n == *b));
    if way.is_empty() || !in_bin {
        return vec![real.into()];
    }
    let beside = BESIDE.map(|n| above(parent).join(n));
    let beside = beside.into_iter().filter(|p| p.is_dir());
    std::iter::once(parent.to_path_buf())
        .chain(beside)
        .collect()
}

fn os(paths: Vec<PathBuf>) -> Vec<OsString> {
    paths.into_iter().map(PathBuf::into_os_string).collect()
}

// The places by their path under a home ("*" for all names that start so), each with whether it is an account's, a
// browser's or a password manager's alone.
#[pyclass(frozen)]
struct Places {
    places: Vec<(String, bool)>,
    // The variables that name a folder a person may have moved, with where it is under a home; those that name one in
    // which some files are an account's, with these; those that name an adapter's, with what is under it; and those
    // that name a file or folder itself.
    xdg: Vec<(String, String)>,
    moved_in: Vec<(String, Vec<String>)>,
    led: Vec<(String, String)>,
    moved: Vec<String>,
}

#[pymethods]
impl Places {
    #[new]
    fn new(
        places: Vec<(String, bool)>,
        xdg: Vec<(String, String)>,
        moved_in: Vec<(String, Vec<String>)>,
        led: Vec<(String, String)>,
        moved: Vec<String>,
    ) -> Self {
        Places {
            places,
            xdg,
            moved_in,
            led,
            moved,
        }
    }

    // Returns: The places a project's code may not read, whether they are there or not, in ``homes`` and where the
    //   variables of ``env`` put them: {place: whether it is an account's alone}. ``user``: os.path.expanduser("~").
    fn closed<'py>(
        &self,
        py: Python<'py>,
        env: &Bound<'py, PyAny>,
        homes: Vec<PathBuf>,
        user: OsString,
    ) -> PyResult<Bound<'py, PyDict>> {
        let get = |name: &str| -> PyResult<Option<Vec<u8>>> {
            let value: Option<OsString> = env.call_method1("get", (name,))?.extract()?;
            Ok(value.map(OsString::into_encoded_bytes))
        };
        let or_user = |home: &Option<Vec<u8>>| match home {
            Some(home) if !home.is_empty() => home.clone(),
            _ => user.as_encoded_bytes().to_vec(),
        };
        let was = get("HOME")?;
        let about = or_user(&was);
        let value = |name: &str| -> PyResult<PathBuf> {
            Ok(path_of(&at_home(&get(name)?.unwrap_or_default(), &about)))
        };
        let home = was.map(|h| at_home(&h, &about).into_owned());
        let mut homes = homes;
        if let Some(own) = home.as_ref().filter(|h| !h.is_empty()) {
            let own = plain(&path_of(own));
            // (By their text: to Python "//home" is another than "/home".)
            if !homes.iter().any(|h| raw(h) == raw(&own)) {
                homes.push(own);
            }
        }
        let mut found = Found::default();
        let real_homes: Vec<PathBuf> = homes.iter().map(|h| found.real(h)).collect();
        let out = PyDict::new(py);
        let add = |path: PathBuf, account: bool| -> PyResult<()> {
            let path = path.into_os_string();
            let was = out.get_item(&path)?;
            let was = was.is_some_and(|w| w.is_truthy().unwrap_or(false));
            out.set_item(path, was || account)
        };
        for h in &homes {
            for (pattern, alone) in &self.places {
                for p in found.under(h, pattern) {
                    add(p, *alone)?;
                }
            }
        }
        // (A variable that names the whole home, or more, says nothing of an account.)
        let top = |name: &str| Ok::<_, PyErr>(Some(value(name)?).filter(|v| v.is_absolute()));
        for (name, under) in &self.xdg {
            let Some(top) = top(name)? else {
                continue;
            };
            for (pattern, alone) in &self.places {
                for p in pattern
                    .strip_prefix(under.as_str())
                    .map(|rest| found.under(&top, rest))
                    .unwrap_or_default()
                {
                    add(p, *alone)?;
                }
            }
        }
        for (name, files) in &self.moved_in {
            if let Some(top) = top(name)? {
                files.iter().try_for_each(|f| add(top.join(f), true))?;
            }
        }
        for (name, under) in &self.led {
            let Some(mut place) = top(name)? else {
                continue;
            };
            if !under.is_empty() {
                place.push(under);
            }
            if !found.is_too_wide(&place, &real_homes) {
                add(place, false)?;
            }
        }
        let home = or_user(&home);
        for name in &self.moved {
            let value = value(name)?;
            // (One of these names several.)
            let many = name == "KUBECONFIG";
            for p in raw(&value).split(|b| many && *b == LIST_SEP) {
                let place = path_of(&at_home(p, &home));
                if !p.is_empty() && !found.is_too_wide(&place, &real_homes) {
                    add(place, true)?;
                }
            }
        }
        Ok(out)
    }
}

// Returns: (those of ``closed`` [(place, whether it is an account's alone)] and what their links lead to: closed to a
//   project's code with the working folder ``cwd``; what of that stays readable), for a program that is started with the PATH
//   ``path``. ``written``: the folders agents may write beside cwd; ``private``: Haskap's own and the temporary folders.
#[pyfunction]
fn scope(
    py: Python<'_>,
    closed: &Bound<'_, PyDict>,
    homes: Vec<PathBuf>,
    cwd: PathBuf,
    path: OsString,
    written: HashSet<PathBuf>,
    private: Vec<PathBuf>,
) -> PyResult<(Vec<OsString>, Vec<OsString>)> {
    let mut shut: Vec<(PathBuf, bool)> = Vec::with_capacity(closed.len());
    for (place, account) in closed {
        shut.push((place.extract()?, account.extract()?));
    }
    Ok(py.detach(|| {
        let mut found = Found::default();
        let here = found.real(&cwd);
        // (The project itself may be such a place, ~/.claude as a repository: its own code reads it.)
        shut.retain(|(place, _)| found.real(place) != here);
        if cfg!(any(windows, target_os = "macos")) {
            // (A sandbox there reads only what it is given, and none of these is.)
            return (os(shut.into_iter().map(|s| s.0).collect()), Vec::new());
        }
        let homes: Vec<PathBuf> = homes.iter().map(|h| found.real(h)).collect();
        let is_home = |f: &Path| homes.iter().any(|h| h == f);
        let whole = project_of(&here, is_home, &PROJECT).unwrap_or_else(|| here.clone());
        let mut theirs = vec![here.clone(), whole.clone()];
        theirs.extend(written);
        theirs.extend(private.iter().map(|p| found.real(p)));
        let on_path = found.on_path(path.as_encoded_bytes(), &theirs);
        let hide = found.folders(shut.iter().map(|s| s.0.as_path()));
        let started = opens(&hide, &homes, &on_path).1.into_iter().collect();
        let project = project_of(&here, is_home, &[".git"]).unwrap_or(whole);
        let more = found.linked(&shut, &project, &started, &homes);
        let every: Vec<PathBuf> = shut.into_iter().map(|s| s.0).chain(more).collect();
        let hide = found.folders(every.iter().map(PathBuf::as_path));
        let (opened, started) = opens(&hide, &homes, &on_path);
        let usable = found.programs(&hide, opened, started, &cwd);
        (os(every), os(usable))
    }))
}

// Returns: ``folders``, links resolved, and the project each is in, but for those of ``known`` (and theirs). ``homes``: no
//   project is one of these or above it.
#[pyfunction]
fn written(
    folders: Vec<PathBuf>,
    homes: Vec<PathBuf>,
    known: HashSet<PathBuf>,
) -> HashSet<OsString> {
    let (mut found, mut out) = (Found::default(), HashSet::new());
    let homes: Vec<PathBuf> = homes.iter().map(|h| found.real(h)).collect();
    for folder in folders {
        let real = found.real(&folder);
        if !known.contains(&real) && !out.contains(real.as_os_str()) {
            let whole = project_of(&real, |f| homes.iter().any(|h| h == f), &PROJECT);
            out.extend(whole.map(PathBuf::into_os_string));
            out.insert(real.into());
        }
    }
    out
}

// What harness/runtime/person_places.py calls.
#[pymodule(name = "person_places")]
pub mod part {
    #[pymodule_export]
    use super::{Places, scope, written};
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn a_path_is_cut_as_python_does() {
        for (path, folder, name) in [
            ("/a/b", "/a", "b"),
            ("/a//b", "/a", "b"),
            ("/b", "/", "b"),
            ("//b", "//", "b"),
            ("/a/", "/a", ""),
            ("b", "", "b"),
        ] {
            assert_eq!(split(path.as_bytes()), (folder.as_bytes(), name.as_bytes()));
        }
        for (path, python) in [
            ("//a//b/./", "//a/b"),
            ("///a/../b", "/a/../b"),
            ("/", "/"),
            ("//", "//"),
        ] {
            assert_eq!(plain(Path::new(path)), Path::new(python), "{path}");
            assert_eq!(raw(&plain(Path::new(path))), python.as_bytes());
        }
    }

    #[test]
    fn only_a_python_is_one() {
        for name in ["python", "python3", "python3.12"] {
            assert!(is_python(name.as_bytes()), "{name}");
        }
        for name in [
            "python2",
            "python3.",
            "python3.1a",
            "pythonx",
            "python-config",
        ] {
            assert!(!is_python(name.as_bytes()), "{name}");
        }
    }
}
