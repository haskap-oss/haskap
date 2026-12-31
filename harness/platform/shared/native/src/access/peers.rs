// harness/platform/shared/native/src/access/peers.rs
// Purpose: Names the process at the other end of a loopback connection to Haskap's server from what the Linux
//   kernel shows of it, never from anything the caller sends: the socket table gives the caller's end of the
//   connection, /proc/<pid>/fd the process that holds it, /proc/<pid>/ns/pid whether it is in this server's pid
//   namespace. (macOS answers from its own tables: harness/access/peers.py.)
// Used by: harness/access/peers.py.

use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::net::{Ipv4Addr, Ipv6Addr};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering::Relaxed};
use std::time::{Duration, Instant};

use pyo3::prelude::*;

// The longest chain of parents walked from the caller to this server's namespace.
const MAX_DEPTH: usize = 64;

// One end of a connection as the socket tables print it: an IPv4 address also in its IPv6 form.
fn forms(ip: &str, port: u16) -> Vec<String> {
    // Each four bytes of an address are printed as one number in this computer's byte order.
    let hex = |bytes: &[u8]| -> String {
        bytes
            .as_chunks::<4>()
            .0
            .iter()
            .map(|b| format!("{:08X}", u32::from_ne_bytes(*b)))
            .collect()
    };
    if let Ok(v4) = ip.parse::<Ipv4Addr>() {
        let mapped = v4.to_ipv6_mapped().octets();
        return vec![
            format!("{}:{port:04X}", hex(&v4.octets())),
            format!("{}:{port:04X}", hex(&mapped)),
        ];
    }
    let plain = ip.split('%').next().unwrap_or_default();
    plain
        .parse::<Ipv6Addr>()
        .map(|v6| vec![format!("{}:{port:04X}", hex(&v6.octets()))])
        .unwrap_or_default()
}

// Returns: The inode of the socket whose local end is ``peer`` and whose remote end is ``server``; None when
//   the tables name none.
fn socket_inode(peer: &(String, u16), server: &(String, u16)) -> Option<u64> {
    let (local, remote) = (forms(&peer.0, peer.1), forms(&server.0, server.1));
    ["/proc/net/tcp", "/proc/net/tcp6"]
        .iter()
        .find_map(|table| {
            let lines = BufReader::new(File::open(table).ok()?).lines();
            for line in lines.skip(1).map_while(Result::ok) {
                let fields: Vec<&str> = line.split_ascii_whitespace().take(10).collect();
                if let [_, here, there, .., inode] = fields[..]
                    && fields.len() == 10
                    && local.iter().any(|x| x == here)
                    && remote.iter().any(|x| x == there)
                {
                    return inode.parse().ok();
                }
            }
            None
        })
        .filter(|inode| *inode != 0)
}

// Returns: The names in folder ``path``, none when it cannot be listed.
fn names(path: &str) -> Vec<OsString> {
    fs::read_dir(path)
        .map(|all| all.flatten().map(|e| e.file_name()).collect())
        .unwrap_or_default()
}

// The process found last (0: none): the person's browser opens every connection of its page, so it is asked before
// the others, whose open files take the longest to read.
static LAST: AtomicU32 = AtomicU32::new(0);

// Returns: A process (this one first, then the one found last, then every other one this user can read) that holds
//   the socket ``inode``; None when none is found before ``deadline``.
fn holder(inode: u64, deadline: Instant) -> Option<u32> {
    let wanted = PathBuf::from(format!("socket:[{inode}]"));
    let first = [std::process::id(), LAST.load(Relaxed)];
    let others = std::iter::once_with(|| names("/proc"))
        .flatten()
        .filter_map(|n| n.to_str()?.parse().ok())
        .filter(|pid| !first.contains(pid));
    for pid in first.into_iter().filter(|pid| *pid != 0).chain(others) {
        if Instant::now() > deadline {
            return None;
        }
        let folder = format!("/proc/{pid}/fd");
        let held = names(&folder).into_iter().any(|fd| {
            fs::read_link(PathBuf::from(&folder).join(fd)).is_ok_and(|held| held == wanted)
        });
        if held {
            LAST.store(pid, Relaxed);
            return Some(pid);
        }
    }
    None
}

// Returns: The pid namespace of ``process`` ("self" or a pid) as the kernel names it ("pid:[4026531836]"); None
//   when it cannot be read.
fn namespace(process: &str) -> Option<String> {
    let link = fs::read_link(format!("/proc/{process}/ns/pid")).ok()?;
    link.into_os_string()
        .into_string()
        .ok()
        .filter(|ns| !ns.is_empty())
}

// Returns: The parent of process ``pid``; None when it has none here or cannot be read.
fn parent(pid: u32) -> Option<u32> {
    let status = fs::read(format!("/proc/{pid}/status")).ok()?;
    let status = String::from_utf8_lossy(&status);
    let row = status.lines().find_map(|line| line.strip_prefix("PPid:"))?;
    row.trim().parse().ok().filter(|pid| *pid != 0)
}

// Where a caller is: the outermost pid namespace below this server's it is in, and whether a sandbox made that
// namespace, or it could not be shown that none did.
type Elsewhere = (String, bool);

// Returns: Where process ``pid`` is by its line of parents; None when it is in namespace ``mine`` or cannot be
//   read.
fn elsewhere(pid: u32, mine: &str) -> Option<Elsewhere> {
    let named = |ns: &str| {
        let inode = ns.rsplit_once('[').map_or(ns, |(_, rest)| rest);
        format!("pidns:{}", inode.trim_end_matches(']'))
    };
    let mut below = namespace(&pid.to_string()).filter(|ns| ns != mine)?;
    let mut at = pid;
    for _ in 0..MAX_DEPTH {
        let Some(up) = parent(at) else { break };
        let Some(its) = namespace(&up.to_string()) else {
            break;
        };
        if its == mine {
            // ``at`` started the outermost namespace below this one; its parent, here, is what made it.
            let made_by = fs::read(format!("/proc/{up}/comm")).unwrap_or_default();
            let made_by = String::from_utf8_lossy(&made_by);
            return Some((named(&below), made_by.trim() == "bwrap"));
        }
        (below, at) = (its, up);
    }
    // Not traced back to this namespace: still not this one, and not shown not to be a sandbox.
    Some((named(&below), true))
}

#[pymodule(name = "peers")]
pub mod part {
    use super::*;

    // Returns: Where the process is that connected from ``peer`` to ``server`` (address and port); None when it
    //   is in this server's pid namespace or cannot be established within ``budget`` seconds.
    #[pyfunction]
    fn caller(
        py: Python<'_>,
        peer: (String, u16),
        server: (String, u16),
        budget: f64,
    ) -> Option<Elsewhere> {
        let budget = Duration::try_from_secs_f64(budget).unwrap_or_default();
        py.detach(|| {
            let deadline = Instant::now() + budget;
            let mine = namespace("self")?;
            elsewhere(holder(socket_inode(&peer, &server)?, deadline)?, &mine)
        })
    }
}
