// harness/platform/shared/native/src/access/peers.rs
// Purpose: Names the process at the other end of a loopback connection to Haskap's server from what the Linux
//   kernel shows of it, never from anything the caller sends: the socket table gives the caller's end of the
//   connection, /proc/<pid>/fd the process that holds it, /proc/<pid>/ns/pid whether it is in this server's pid
//   namespace. (macOS answers from its own tables: harness/access/peers.py.)
// Used by: harness/access/peers.py.

use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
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

// Returns: The address ``ip`` names, without the network interface it may name too; an IPv4 address in its IPv6 form as
//   that IPv4 address.
fn address(ip: &str) -> Option<IpAddr> {
    let plain = ip.split('%').next().unwrap_or_default();
    plain.parse::<IpAddr>().ok().map(|ip| ip.to_canonical())
}

// Returns: The inode of the TCP socket whose local end is ``peer`` and whose remote end is ``server``, as the kernel
//   answers for that one alone (sock_diag(7)), however many connections this computer has: 0 for one its process
//   closed; None when it does not answer that here.
#[cfg(target_os = "linux")]
fn asked(peer: &(String, u16), server: &(String, u16)) -> Option<u64> {
    use rustix::net::{self, AddressFamily, RecvFlags, SendFlags, SocketFlags, SocketType};

    const BY_FAMILY: u16 = 20; // SOCK_DIAG_BY_FAMILY
    const REQUEST: u16 = 1; // NLM_F_REQUEST
    const TCP: u8 = 6;
    const HEADER: usize = 16; // struct nlmsghdr
    let (from, to) = (address(&peer.0)?, address(&server.0)?);
    // (Each address in sixteen bytes, an IPv4 one in the first four.)
    let wide = |ip: IpAddr| match ip {
        IpAddr::V4(ip) => {
            let mut all = [0; 16];
            all[..4].copy_from_slice(&ip.octets());
            all
        }
        IpAddr::V6(ip) => ip.octets(),
    };
    let family = match (from, to) {
        (IpAddr::V4(_), IpAddr::V4(_)) => AddressFamily::INET,
        (IpAddr::V6(_), IpAddr::V6(_)) => AddressFamily::INET6,
        _ => return None,
    };
    let ends = [peer.1.to_be_bytes(), server.1.to_be_bytes()].concat();
    // struct inet_diag_req_v2: every state, the two ends, on any interface, whatever its cookie.
    let family = u8::try_from(family.as_raw()).ok()?;
    let mut question = vec![family, TCP, 0, 0];
    question.extend(u32::MAX.to_ne_bytes());
    question.extend(&ends);
    question.extend(wide(from));
    question.extend(wide(to));
    question.extend([0; 4]);
    question.extend([0xff; 8]);
    let mut message = u32::try_from(HEADER + question.len())
        .ok()?
        .to_ne_bytes()
        .to_vec();
    message.extend(BY_FAMILY.to_ne_bytes());
    message.extend(REQUEST.to_ne_bytes());
    message.extend([0; 8]);
    message.extend(question);
    let (kind, closed) = (SocketType::DGRAM, SocketFlags::CLOEXEC);
    let of = Some(net::netlink::SOCK_DIAG);
    let kernel = net::socket_with(AddressFamily::NETLINK, kind, closed, of).ok()?;
    net::send(&kernel, &message, SendFlags::empty()).ok()?;
    // (The kernel has answered by the time it took the question.)
    let mut answer = [0u8; 1024];
    let (got, _) = net::recv(&kernel, &mut answer, RecvFlags::DONTWAIT).ok()?;
    let answer = answer.get(..got)?;
    // struct inet_diag_msg: four bytes, the ends, and the inode last of its 72. (An error is another kind of message.)
    let is_it = answer.get(4..6)? == BY_FAMILY.to_ne_bytes()
        && answer.get(HEADER + 4..HEADER + 8)? == ends.as_slice();
    let inode = answer.get(HEADER + 68..HEADER + 72)?.try_into().ok()?;
    is_it.then(|| u32::from_ne_bytes(inode).into())
}

#[cfg(not(target_os = "linux"))]
fn asked(_: &(String, u16), _: &(String, u16)) -> Option<u64> {
    None
}

// Returns: The inode of the socket whose local end is ``peer`` and whose remote end is ``server``; None when its
//   process closed it or there is none. (The tables list every connection of this computer: with many thousands, which
//   any program here can make, reading them takes longer than a lookup may. So the kernel is asked for this one first.)
fn socket_inode(peer: &(String, u16), server: &(String, u16)) -> Option<u64> {
    asked(peer, server)
        .or_else(|| listed(peer, server))
        .filter(|inode| *inode != 0)
}

// Returns: The inode of the socket whose local end is ``peer`` and whose remote end is ``server`` in the kernel's
//   tables; None when they name none.
fn listed(peer: &(String, u16), server: &(String, u16)) -> Option<u64> {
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

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    use std::net::{TcpListener, TcpStream};

    // The kernel's own answer is what its tables say, for either kind of address; a closed or unknown one has none.
    #[test]
    fn the_answer_is_what_the_tables_say() {
        let named = |a: std::net::SocketAddr| (a.ip().to_string(), a.port());
        for (bound, to) in [
            ("127.0.0.1:0", "127.0.0.1"),
            ("[::1]:0", "::1"),
            ("[::]:0", "127.0.0.1"),
        ] {
            let Ok(server) = TcpListener::bind(bound) else {
                continue;
            };
            let port = server.local_addr().unwrap().port();
            let client = TcpStream::connect((to, port)).unwrap();
            let (conn, _) = server.accept().unwrap();
            // (The dual server names an IPv4 caller in its IPv6 form.)
            let ends = (
                named(conn.peer_addr().unwrap()),
                named(conn.local_addr().unwrap()),
            );
            let plain = (
                named(client.local_addr().unwrap()),
                named(client.peer_addr().unwrap()),
            );
            let inode = listed(&plain.0, &plain.1);
            assert!(inode.is_some_and(|i| i != 0), "{bound}");
            assert_eq!(asked(&ends.0, &ends.1), inode, "{bound}");
            assert_eq!(
                holder(inode.unwrap(), Instant::now() + Duration::from_secs(9)),
                Some(std::process::id())
            );
            drop(client);
            assert_eq!(socket_inode(&ends.0, &ends.1), None, "{bound}");
        }
        let (peer, server) = (("127.0.0.1".into(), 1), ("127.0.0.1".into(), 2));
        assert_eq!(asked(&peer, &server).unwrap_or(0), 0);
        for odd in ["", "no address", "127.0.0.1%lo%", "::1"] {
            assert_eq!(asked(&(odd.into(), 1), &server).unwrap_or(0), 0);
        }
    }
}
