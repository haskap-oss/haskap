// harness/platform/shared/native/src/runtime/processes.rs
// Purpose: What Linux's /proc says of the processes on this computer (whose child each is, when it started,
//   what it was started with and carries), read for one or for all at once without holding up the rest of
//   Haskap; which of them are one run's (Tree); and a signal sent only to the process that was looked at,
//   never to one that took its number since. macOS and Windows have no /proc: there the Python modules
//   in front read the same through harness/platform/macos and windows, and only Tree is asked.
// Used by: harness/runtime/run_control.py, switchgate.py, toolchains.py, untrusted.py and harness/install.py.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::ffi::OsString;
use std::fs;
use std::io;
use std::time::{Duration, Instant};

use indexmap::IndexMap;
use memchr::memmem;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

// A process as /proc/<pid>/stat has it.
#[derive(Clone, Debug, PartialEq)]
struct Stat {
    state: String,
    ppid: i64,
    pgrp: i64,
    session: i64,
    // Its start, in clock ticks since the computer's (digits, as the kernel writes them).
    start: String,
}

impl Stat {
    // Returns: What a stat file's text says, read after its last ")" (a program's name may hold spaces and
    //   ")"), or None when it is not whole.
    fn parsed(raw: &str) -> Option<Self> {
        let f: Vec<&str> = raw.rsplit_once(')')?.1.split_ascii_whitespace().collect();
        Some(Stat {
            state: (*f.first()?).into(),
            ppid: f.get(1)?.parse().ok()?,
            pgrp: f.get(2)?.parse().ok()?,
            session: f.get(3)?.parse().ok()?,
            start: (*f.get(19)?).into(),
        })
    }

    // Returns: Process ``pid``'s, or None when there is none. (The kernel cuts a program's name at 15 bytes, in
    //   the middle of a letter too, so the text need not be whole; what is read comes after the name.)
    fn of(pid: i64) -> Option<Self> {
        let raw = fs::read(format!("/proc/{pid}/stat")).ok()?;
        Self::parsed(&String::from_utf8_lossy(&raw))
    }

    // Whether it has ended (and is only not reaped yet).
    fn is_ended(&self) -> bool {
        matches!(self.state.as_str(), "Z" | "X")
    }
}

// Returns: The numbers of the processes there are.
fn pids() -> io::Result<Vec<i64>> {
    let mut out = Vec::new();
    for entry in fs::read_dir("/proc")? {
        let name = entry?.file_name();
        if name.as_encoded_bytes().iter().all(u8::is_ascii_digit) {
            out.extend(name.to_str().and_then(|n| n.parse::<i64>().ok()));
        }
    }
    Ok(out)
}

// Returns: The pieces of ``data`` between NULs.
fn pieces(data: &[u8]) -> impl Iterator<Item = &[u8]> {
    data.split(|b| *b == 0)
}

fn environ(pid: i64) -> io::Result<Vec<u8>> {
    fs::read(format!("/proc/{pid}/environ"))
}

// Returns: Whether process ``pid``'s environment holds exactly ``item``.
fn has_in_environ(pid: i64, item: &[u8]) -> bool {
    environ(pid).is_ok_and(|env| pieces(&env).any(|e| e == item))
}

type Row<'a> = (&'a str, i64, i64, i64, &'a str);

// Returns: ``stat`` as Python's (state, ppid, pgrp, session, start).
fn row(stat: &Stat) -> Row<'_> {
    (&stat.state, stat.ppid, stat.pgrp, stat.session, &stat.start)
}

#[pyfunction]
fn stat(py: Python<'_>, pid: i64) -> PyResult<Option<Bound<'_, PyAny>>> {
    let found = py.detach(|| Stat::of(pid));
    found
        .map(|s| Ok(row(&s).into_pyobject(py)?.into_any()))
        .transpose()
}

// Returns: What process ``pid`` was started with ([] when that cannot be read).
#[pyfunction]
fn arguments(py: Python<'_>, pid: i64) -> Vec<Bound<'_, PyBytes>> {
    let Ok(raw) = py.detach(|| fs::read(format!("/proc/{pid}/cmdline"))) else {
        return Vec::new();
    };
    let mut all: Vec<_> = pieces(&raw).map(|a| PyBytes::new(py, a)).collect();
    all.pop();
    all
}

#[pyfunction]
fn carries(py: Python<'_>, pid: i64, item: &[u8]) -> bool {
    py.detach(|| has_in_environ(pid, item))
}

// Returns: The processes that carry ``item`` in their environment and whose parent does not.
#[pyfunction]
fn first_carriers(py: Python<'_>, item: &[u8]) -> PyResult<Vec<i64>> {
    let found = py.detach(|| -> io::Result<_> {
        let of = |pid: &i64| {
            has_in_environ(*pid, item)
                && Stat::of(*pid).is_some_and(|s| !has_in_environ(s.ppid, item))
        };
        Ok(pids()?.into_iter().filter(of).collect())
    });
    Ok(found?)
}

// Returns: Every process there is by its parent's number.
// Errors: UnicodeDecodeError for a program whose name is no text.
#[pyfunction]
fn children(py: Python<'_>) -> PyResult<IndexMap<i64, Vec<i64>>> {
    py.detach(|| {
        let mut out: IndexMap<i64, Vec<i64>> = IndexMap::new();
        for pid in pids()? {
            let Ok(raw) = fs::read(format!("/proc/{pid}/stat")) else {
                continue;
            };
            if let Some(stat) = Stat::parsed(&String::from_utf8(raw)?) {
                out.entry(stat.ppid).or_default().push(pid);
            }
        }
        Ok(out)
    })
}

// Returns: The children of process ``parent`` that have not ended.
#[pyfunction]
fn children_of(py: Python<'_>, parent: i64) -> PyResult<Vec<i64>> {
    let found = py.detach(|| -> io::Result<_> {
        let of = |pid: &i64| {
            let raw = fs::read(format!("/proc/{pid}/stat")).unwrap_or_default();
            Stat::parsed(&String::from_utf8_lossy(&raw))
                .is_some_and(|s| s.ppid == parent && !s.is_ended())
        };
        Ok(pids()?.into_iter().filter(of).collect())
    });
    Ok(found?)
}

// Waits up to ``wait`` seconds until process ``pid`` is stopped, or has ended.
#[pyfunction]
fn held(py: Python<'_>, pid: i64, wait: f64) {
    py.detach(|| {
        let end = Instant::now() + Duration::from_secs_f64(wait.clamp(0.0, 3600.0));
        while Instant::now() < end {
            match Stat::of(pid) {
                Some(s) if !matches!(s.state.as_str(), "T" | "t" | "Z" | "X") => {
                    std::thread::sleep(Duration::from_millis(2));
                }
                _ => return,
            }
        }
    });
}

// ---- What runs from a folder, and what holds a port

// Returns: (process, its arguments) of each that has ``part`` in one of them.
#[pyfunction]
fn with_argument(py: Python<'_>, part: &str) -> PyResult<Vec<(i64, Vec<String>)>> {
    let found = py.detach(|| -> io::Result<_> {
        let of = |pid: i64| {
            let raw = fs::read(format!("/proc/{pid}/cmdline")).ok()?;
            memmem::find(&raw, part.as_bytes())?;
            let args = pieces(&raw).map(|a| String::from_utf8_lossy(a).into_owned());
            Some((pid, args.collect()))
        };
        Ok(pids()?.into_iter().filter_map(of).collect())
    });
    Ok(found?)
}

// Returns: The processes but this one that have a path beneath ``folder`` (ending in "/") in an
//   argument, or run a program in it.
#[pyfunction]
fn running_from(py: Python<'_>, folder: OsString) -> PyResult<Vec<i64>> {
    let own = i64::from(std::process::id());
    let found = py.detach(|| -> io::Result<_> {
        // (A folder whose name is no text is in no argument as Haskap reads them.)
        let named = folder.to_str().map(|p| memmem::Finder::new(p.as_bytes()));
        let of = |pid: &i64| {
            let Ok(raw) = fs::read(format!("/proc/{pid}/cmdline")) else {
                return false;
            };
            *pid != own
                && (named.as_ref().is_some_and(|name| {
                    pieces(&raw).any(|a| name.find(String::from_utf8_lossy(a).as_bytes()).is_some())
                }) || fs::read_link(format!("/proc/{pid}/exe")).is_ok_and(|exe| {
                    let exe = exe.as_os_str().as_encoded_bytes();
                    exe.starts_with(folder.as_encoded_bytes())
                }))
        };
        Ok(pids()?.into_iter().filter(of).collect())
    });
    Ok(found?)
}

// Returns: The inodes of the TCP sockets listening on ``port`` (/proc/net/tcp and tcp6).
fn listening(port: u32) -> HashSet<String> {
    ["/proc/net/tcp", "/proc/net/tcp6"]
        .iter()
        .filter_map(|table| fs::read_to_string(table).ok())
        .flat_map(|text| {
            let of = |line: &str| {
                let f: Vec<&str> = line.split_ascii_whitespace().collect();
                let at = f.get(1)?.rsplit_once(':')?.1;
                let here = f.get(3) == Some(&"0A") && u32::from_str_radix(at, 16) == Ok(port);
                (here && *f.get(9)? != "0").then(|| f[9].to_owned())
            };
            text.lines().skip(1).filter_map(of).collect::<Vec<_>>()
        })
        .collect()
}

// Returns: Whether one of process ``pid``'s open files is a socket listening on ``port``.
#[pyfunction]
fn holds_port(py: Python<'_>, pid: i64, port: u32) -> bool {
    py.detach(|| {
        let want: HashSet<OsString> = listening(port)
            .iter()
            .map(|i| format!("socket:[{i}]").into())
            .collect();
        let Ok(open) = fs::read_dir(format!("/proc/{pid}/fd")) else {
            return false;
        };
        open.flatten()
            .any(|fd| fs::read_link(fd.path()).is_ok_and(|to| want.contains(to.as_os_str())))
    })
}

// ---- A signal for the process that was looked at

// Sends signal ``sig`` to process ``pid`` when ``is_it`` still says so once it is held (by a descriptor of
//   its own, so that no other can take its number meanwhile; where none can be had, only ``by_number``).
// Returns: Whether it was sent.
#[cfg(target_os = "linux")]
fn signalled(pid: i64, sig: i32, by_number: bool, is_it: impl Fn() -> bool) -> bool {
    use rustix::process::{self as os, Pid, PidfdFlags, Signal};

    let (Some(pid), Some(sig)) = (
        i32::try_from(pid).ok().and_then(Pid::from_raw),
        Signal::from_named_raw(sig),
    ) else {
        return false;
    };
    match os::pidfd_open(pid, PidfdFlags::empty()) {
        Ok(fd) => is_it() && os::pidfd_send_signal(fd, sig).is_ok(),
        Err(_) => by_number && is_it() && os::kill_process(pid, sig).is_ok(),
    }
}

#[cfg(not(target_os = "linux"))]
fn signalled(_pid: i64, _sig: i32, _by_number: bool, _is_it: impl Fn() -> bool) -> bool {
    false
}

// Sends signal ``sig`` to process ``pid`` while it is the one that started at ``start``.
#[pyfunction]
fn send(py: Python<'_>, pid: i64, start: &str, sig: i32) -> bool {
    py.detach(|| {
        signalled(pid, sig, true, || {
            Stat::of(pid).is_some_and(|s| s.start == start)
        })
    })
}

// Sends signal ``sig`` to every other process that carries ``item`` in its environment, twice over: one
//   may have started another while the first round ran.
// Returns: How many it was sent to.
#[pyfunction]
fn sweep(py: Python<'_>, item: &[u8], sig: i32) -> usize {
    let own = i64::from(std::process::id());
    py.detach(|| {
        let mut sent = 0;
        for _ in 0..2 {
            // (Read once without holding each: nearly all are others' and carry nothing.)
            let Ok(all) = pids() else {
                return sent;
            };
            sent += all
                .into_iter()
                .filter(|pid| *pid != own && has_in_environ(*pid, item))
                .filter(|pid| signalled(*pid, sig, false, || has_in_environ(*pid, item)))
                .count();
        }
        sent
    })
}

// ---- A run's processes

// How a run's tree asks of the processes there are: Linux's /proc, or what Python read (macOS, Windows).
enum World<'py> {
    Proc,
    Given {
        alive: Bound<'py, PyAny>,
        carries: Bound<'py, PyAny>,
    },
}

impl World<'_> {
    // Whether process ``pid`` runs and is the one that started at ``start`` (and carries ``item``).
    fn alive(&self, pid: i64, start: &str, item: &[u8]) -> PyResult<bool> {
        match self {
            World::Proc => Ok(
                Stat::of(pid).is_some_and(|s| !s.is_ended() && s.start == start)
                    && (item.is_empty() || has_in_environ(pid, item)),
            ),
            World::Given { alive, .. } => alive.call1((pid, start, !item.is_empty()))?.is_truthy(),
        }
    }

    // Whether process ``pid`` carries the run's own word (``item``).
    fn carries(&self, pid: i64, item: &[u8]) -> PyResult<bool> {
        match self {
            World::Proc => Ok(has_in_environ(pid, item)),
            World::Given { carries, .. } => carries.call1((pid,))?.is_truthy(),
        }
    }
}

// A run's processes, each by its number and when it started: they only grow in number (gather).
// harness/runtime/run_control.py says which are the run's, and why.
#[pyclass]
struct Tree {
    root: i64,
    start: String,
    floor: u64,
    // The run's own word as it stands in an environment (NAME=word), empty for none.
    item: Vec<u8>,
    seed: IndexMap<i64, String>,
    leader: bool,
    members: IndexMap<i64, String>,
    // Members known only by the word they carry: they prove no session and no descendant.
    by_word: HashSet<i64>,
}

// Returns: When the process started, as a number (0 for what is none).
fn when(start: &str) -> u64 {
    start.parse().unwrap_or(0)
}

impl Tree {
    // Adds what ``table`` shows of the run to the members. ``ended_root``: the root has ended, but its
    // number is held and so still its own.
    fn add(
        &mut self,
        world: &World<'_>,
        table: &IndexMap<i64, Stat>,
        ended_root: bool,
    ) -> PyResult<()> {
        let mut known = self.seed.clone();
        for (pid, start) in &self.members {
            if !self.by_word.contains(pid) {
                known.insert(*pid, start.clone());
            }
        }
        known.insert(self.root, self.start.clone());
        // The run's processes the table shows as themselves.
        let mut shown: IndexMap<i64, String> = known
            .into_iter()
            .filter(|(pid, start)| {
                table.get(pid).is_some_and(|s| s.start == *start) && when(start) >= self.floor
            })
            .collect();
        let root_alive = world.alive(self.root, &self.start, &self.item)?;
        let mut kids: HashMap<i64, Vec<i64>> = HashMap::new();
        for (pid, stat) in table {
            kids.entry(stat.ppid).or_default().push(*pid);
        }
        let mut todo = Vec::new();
        for (pid, start) in &shown {
            let runs = if *pid == self.root {
                root_alive
            } else {
                world.alive(*pid, start, b"")?
            };
            if runs {
                todo.push((*pid, start.clone()));
            }
        }
        if ended_root && !root_alive {
            todo.push((self.root, self.start.clone()));
        }
        let mut done = HashSet::new();
        while let Some((pid, start)) = todo.pop() {
            if !done.insert(pid) {
                continue;
            }
            self.by_word.remove(&pid);
            let floor = self.floor.max(when(&start));
            for kid in kids.get(&pid).into_iter().flatten() {
                let began = &table[kid].start;
                if when(began) >= floor {
                    todo.push((*kid, began.clone()));
                }
            }
            self.members.insert(pid, start.clone());
            shown.insert(pid, start);
        }
        let mut sessions: BTreeSet<i64> = if self.leader {
            let of = |pid: &i64| table.get(pid).map(|s| s.session);
            shown.keys().filter_map(of).collect()
        } else {
            BTreeSet::new()
        };
        let mut holds = root_alive;
        for (pid, stat) in table {
            if holds {
                break;
            }
            holds = stat.session == self.root
                && when(&stat.start) >= self.floor
                && (shown.get(pid) == Some(&stat.start)
                    || (!self.item.is_empty() && world.carries(*pid, &self.item)?));
        }
        if holds {
            sessions.insert(self.root);
        }
        for (pid, stat) in table {
            if when(&stat.start) < self.floor || stat.is_ended() {
                continue;
            }
            if sessions.contains(&stat.session) {
                self.members.insert(*pid, stat.start.clone());
                self.by_word.remove(pid);
            } else if !self.item.is_empty()
                && !self.members.contains_key(pid)
                && world.carries(*pid, &self.item)?
            {
                self.members.insert(*pid, stat.start.clone());
                self.by_word.insert(*pid);
            }
        }
        Ok(())
    }
}

#[pymethods]
impl Tree {
    #[new]
    fn new(
        root: i64,
        start: String,
        floor: u64,
        item: Vec<u8>,
        seed: IndexMap<i64, String>,
        leader: bool,
    ) -> Self {
        Tree {
            root,
            start,
            floor,
            item,
            seed,
            leader,
            members: IndexMap::new(),
            by_word: HashSet::new(),
        }
    }

    // Adds the run's processes there are now, but those set ``apart`` (number: when it started).
    fn gather(&mut self, py: Python<'_>, apart: HashMap<i64, String>) -> PyResult<()> {
        py.detach(|| {
            let mut table = IndexMap::new();
            for pid in pids()? {
                table.extend(Stat::of(pid).map(|s| (pid, s)));
            }
            table.retain(|pid, s: &mut Stat| apart.get(pid) != Some(&s.start));
            self.add(&World::Proc, &table, false)
        })
    }

    // As gather, of the processes in ``table`` (run_control.proc_stat of each), read by Python.
    fn gather_from<'py>(
        &mut self,
        table: IndexMap<i64, Bound<'py, PyDict>>,
        ended_root: bool,
        alive: Bound<'py, PyAny>,
        carries: Bound<'py, PyAny>,
    ) -> PyResult<()> {
        let word = |row: &Bound<'py, PyDict>, key: &str| -> PyResult<Bound<'py, PyAny>> {
            row.as_any().get_item(key)
        };
        let table = table
            .into_iter()
            .map(|(pid, row)| {
                let stat = Stat {
                    state: word(&row, "state")?.extract()?,
                    ppid: word(&row, "ppid")?.extract()?,
                    pgrp: 0,
                    session: word(&row, "session")?.extract()?,
                    start: word(&row, "start")?.extract()?,
                };
                Ok((pid, stat))
            })
            .collect::<PyResult<_>>()?;
        self.add(&World::Given { alive, carries }, &table, ended_root)
    }

    #[getter]
    fn members(&self) -> IndexMap<i64, String> {
        self.members.clone()
    }
}

// What the Python modules in front call.
#[pymodule(name = "processes")]
pub mod part {
    #[pymodule_export]
    use super::{
        Tree, arguments, carries, children, children_of, first_carriers, held, holds_port,
        running_from, send, stat, sweep, with_argument,
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_with_brackets_and_spaces_is_read_past() {
        let raw = "7 (a) (b c) S 1 2 3 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 99 0";
        let stat = Stat::parsed(raw).unwrap();
        assert_eq!(row(&stat), ("S", 1, 2, 3, "99"));
        assert_eq!(Stat::parsed("7 (a) S 1 2"), None);
        assert_eq!(Stat::parsed(""), None);
    }
}
