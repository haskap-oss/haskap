// harness/platform/shared/native/src/access/peers.rs
// Purpose: Names the process at the other end of a loopback connection to Haskap's server from what the Linux
//   kernel shows of it, never from anything the caller sends: the socket table gives the caller's end of the
//   connection, /proc/<pid>/fd the process that holds it, /proc/<pid>/ns/pid whether it is in this server's pid
//   namespace. One that hides which it is counts as one in a sandbox. (macOS answers from its own tables: harness/access/peers.py.)
// Used by: harness/access/peers.py.

use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, ErrorKind};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::path::{Path, PathBuf};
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

// What this computer has of one end of a connection.
#[derive(Debug, PartialEq)]
enum End {
    // A socket: its inode (0: its process closed it, or ended), the user who made it, whether the connection stands.
    Here { inode: u64, user: u32, stands: bool },
    // None: its process is gone, or it is on another computer.
    Absent,
    // That cannot be asked here.
    Unknown,
}

// The number of a connection's state while it stands (TCP_ESTABLISHED).
const STANDS: u8 = 1;

// Returns: The TCP socket whose local end is ``here`` and whose remote end is ``there``, as the kernel answers for that
//   one alone (sock_diag(7)), however many connections this computer has; None when it does not answer that.
#[cfg(target_os = "linux")]
fn asked(here: &(String, u16), there: &(String, u16)) -> Option<End> {
    use rustix::net::{self, AddressFamily, RecvFlags, SendFlags, SocketFlags, SocketType};

    const BY_FAMILY: u16 = 20; // SOCK_DIAG_BY_FAMILY
    const REQUEST: u16 = 1; // NLM_F_REQUEST
    const ERROR: u16 = 2; // NLMSG_ERROR
    const TCP: u8 = 6;
    const HEADER: usize = 16; // struct nlmsghdr
    let (from, to) = (address(&here.0)?, address(&there.0)?);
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
    let ends = [here.1.to_be_bytes(), there.1.to_be_bytes()].concat();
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
    let number = |at: usize| Some(u32::from_ne_bytes(answer.get(at..at + 4)?.try_into().ok()?));
    let what = answer.get(4..6)?;
    if what == ERROR.to_ne_bytes() {
        // (struct nlmsgerr: the error, below zero, first.)
        let none = -rustix::io::Errno::NOENT.raw_os_error();
        return (number(HEADER)? == none.cast_unsigned()).then_some(End::Absent);
    }
    // struct inet_diag_msg: the family, the state, two bytes more, the ends, and last of its 72 the user and the inode.
    let is_it =
        what == BY_FAMILY.to_ne_bytes() && answer.get(HEADER + 4..HEADER + 8)? == ends.as_slice();
    let found = End::Here {
        inode: number(HEADER + 68)?.into(),
        user: number(HEADER + 64)?,
        stands: *answer.get(HEADER + 1)? == STANDS,
    };
    is_it.then_some(found)
}

#[cfg(not(target_os = "linux"))]
fn asked(_: &(String, u16), _: &(String, u16)) -> Option<End> {
    None
}

// Returns: The socket whose local end is ``here`` and whose remote end is ``there``. (The tables list every connection of
//   this computer: with many thousands, which any program here can make, reading them takes longer than a lookup may.
//   So the kernel is asked for this one first.)
fn end(here: &(String, u16), there: &(String, u16)) -> End {
    asked(here, there).unwrap_or_else(|| listed(here, there))
}

// Returns: The socket whose local end is ``here`` and whose remote end is ``there`` in the kernel's tables.
fn listed(here: &(String, u16), there: &(String, u16)) -> End {
    let (local, remote) = (forms(&here.0, here.1), forms(&there.0, there.1));
    let mut tells = false;
    for table in ["/proc/net/tcp", "/proc/net/tcp6"] {
        let Ok(table) = File::open(table) else {
            continue;
        };
        for line in BufReader::new(table).lines().skip(1).map_while(Result::ok) {
            // (Tables that tell anything have this server's own sockets.)
            tells = true;
            let fields: Vec<&str> = line.split_ascii_whitespace().take(10).collect();
            if let [_, a, b, state, _, _, _, user, _, inode] = fields[..]
                && local.iter().any(|x| x == a)
                && remote.iter().any(|x| x == b)
                && let (Ok(inode), Ok(user)) = (inode.parse(), user.parse())
            {
                let stands = u8::from_str_radix(state, 16).is_ok_and(|s| s == STANDS);
                return End::Here {
                    inode,
                    user,
                    stands,
                };
            }
        }
    }
    if tells { End::Absent } else { End::Unknown }
}

// Returns: The names in folder ``path``; None when it cannot be listed.
fn names(path: &str) -> Option<Vec<OsString>> {
    let all = fs::read_dir(path).ok()?;
    Some(all.flatten().map(|e| e.file_name()).collect())
}

// Returns: The numbers that name something in folder ``path``: the processes, or the threads of one.
fn numbers(path: &str) -> Vec<u32> {
    let all = names(path).unwrap_or_default();
    all.iter()
        .filter_map(|n| n.to_str()?.parse().ok())
        .collect()
}

// Returns: The folder of each thread of process ``pid``, its first one's first: another may live on once that one ended.
fn threads(pid: u32) -> impl Iterator<Item = String> {
    let all = std::iter::once_with(move || numbers(&format!("/proc/{pid}/task"))).flatten();
    std::iter::once(pid)
        .chain(all.filter(move |t| *t != pid))
        .map(move |t| format!("/proc/{pid}/task/{t}"))
}

// Returns: Whether the open files of process ``pid`` show that it holds ``wanted``. (That they do not show it proves nothing:
//   a thread can have open files of its own, or wait for an answer on a socket that another one closed.)
fn holds(pid: u32, wanted: &Path, deadline: Instant) -> bool {
    let open = threads(pid).find_map(|thread| {
        let folder = format!("{thread}/fd");
        names(&folder)
            .filter(|all| !all.is_empty())
            .map(|all| (folder, all))
    });
    open.is_some_and(|(folder, all)| {
        all.iter().enumerate().any(|(n, fd)| {
            (n % 256 != 0 || Instant::now() <= deadline)
                && fs::read_link(Path::new(&folder).join(fd)).is_ok_and(|held| held == wanted)
        })
    })
}

// The process found last (0: none): the person's browser opens every connection of its page, so it is asked before
// the others, whose open files take the longest to read.
static LAST: AtomicU32 = AtomicU32::new(0);

// Returns: The pid namespace of process ``pid`` as the kernel names it ("pid:[4026531836]"); None when it cannot be read.
fn namespace(pid: u32) -> Option<String> {
    let of = |folder: String| fs::read_link(format!("{folder}/ns/pid"));
    let link = match of(format!("/proc/{pid}")) {
        // (Its first thread ended.)
        Err(why) if why.kind() == ErrorKind::NotFound => {
            threads(pid).skip(1).find_map(|t| of(t).ok())?
        }
        link => link.ok()?,
    };
    link.into_os_string()
        .into_string()
        .ok()
        .filter(|ns| !ns.is_empty())
}

// What the kernel tells everyone of a process, whoever may look into it.
struct Process {
    name: String,
    parent: u32,
    // How many pid namespaces it is in, from the one of /proc on.
    depth: usize,
    users: Vec<u32>,
    ended: bool,
}

// Returns: Process ``pid``; None when there is none.
fn process(pid: u32) -> Option<Process> {
    let status = fs::read(format!("/proc/{pid}/status")).ok()?;
    let status = String::from_utf8_lossy(&status);
    let row = |name: &str| {
        status
            .lines()
            .find_map(|line| line.strip_prefix(name))
            .map(str::trim)
    };
    Some(Process {
        name: row("Name:")?.to_owned(),
        parent: row("PPid:")?.parse().ok()?,
        depth: row("NSpid:").map_or(1, |all| all.split_ascii_whitespace().count()),
        users: row("Uid:")?
            .split_ascii_whitespace()
            .filter_map(|n| n.parse().ok())
            .collect(),
        ended: row("State:")?.starts_with(['Z', 'X']) && row("Threads:") == Some("1"),
    })
}

// Where a caller is: the outermost pid namespace below this server's it is in, and whether a sandbox made that
// namespace, or it could not be shown that none did.
type Elsewhere = (String, bool);

// Returns: Where a caller is that may be in any of several sandboxes, or was in one that is gone.
fn somewhere() -> Elsewhere {
    ("pidns:?".to_owned(), true)
}

// Returns: Where process ``pid`` is by its line of parents; None when it is in this server's namespace (``depth`` deep), or
//   is gone.
fn elsewhere(pid: u32, depth: usize) -> Option<Elsewhere> {
    let (mut at, mut one) = (pid, process(pid)?);
    if one.depth <= depth {
        return None;
    }
    let named = |at: u32| {
        let inode = namespace(at)
            .and_then(|ns| Some(ns.rsplit_once('[')?.1.trim_end_matches(']').to_owned()));
        inode.map_or_else(
            || format!("pidns:of-{at}"),
            |inode| format!("pidns:{inode}"),
        )
    };
    for _ in 0..MAX_DEPTH {
        let Some(up) = process(one.parent) else {
            break;
        };
        if up.depth <= depth {
            // ``at`` started the outermost namespace below this one; its parent, here, is what made it.
            return Some((named(at), up.name == "bwrap"));
        }
        (at, one) = (one.parent, up);
    }
    // Not traced back to this namespace: still not this one, and not shown not to be a sandbox.
    Some((named(at), true))
}

// Who holds a socket: a process here, one elsewhere, or none whose open files show it.
enum Holder {
    Here,
    There(Elsewhere),
    Hidden,
}

// Returns: Who holds the socket ``wanted``, looked for until ``deadline`` among the processes of this server's namespace
//   (this one first, then the one found last) and for ``more`` after that among the others: one in a sandbox that holds
//   it too is the one that is told.
fn holder(wanted: &Path, depth: usize, deadline: Instant, more: Duration) -> Holder {
    let (me, last) = (std::process::id(), LAST.load(Relaxed));
    let mine = namespace(me);
    let (here, there): (Vec<_>, Vec<_>) = numbers("/proc")
        .into_iter()
        .filter_map(|pid| Some((pid, Some(namespace(pid)?) == mine)))
        .partition(|(_, same)| *same);
    let mut here: Vec<u32> = here.into_iter().map(|(pid, _)| pid).collect();
    here.sort_by_key(|pid| (*pid != me, *pid != last));
    let held = here
        .into_iter()
        .take_while(|_| Instant::now() <= deadline)
        .find(|pid| holds(*pid, wanted, deadline));
    let (until, mut other) = (Instant::now() + more, None);
    for (pid, _) in there {
        if Instant::now() <= until
            && holds(pid, wanted, until)
            && let Some(at) = elsewhere(pid, depth)
        {
            if at.1 {
                return Holder::There(at);
            }
            other = Some(at);
        }
    }
    if let Some(pid) = held {
        LAST.store(pid, Relaxed);
        return Holder::Here;
    }
    other.map_or(Holder::Hidden, Holder::There)
}

// Returns: Where a caller is that no open file shows, by the ``user`` who made its socket (None: not known): in a sandbox
//   if it can be in one. What runs in one has many ways to hide what it holds (it forbids to be looked into, leaves the
//   socket in a message nobody took, waits on one it closed, takes up the time), so as long as a sandbox of this
//   server's user is there, it is in that one. Another user's processes are hidden always (root's, as a gateway is): it is one
//   of them unless none is here.
fn hidden(user: Option<u32>, depth: usize) -> Option<Elsewhere> {
    let me = *process(std::process::id())?.users.get(1)?;
    let of = user.unwrap_or(me);
    let (mut boxes, mut outside) = (Vec::new(), false);
    for pid in numbers("/proc") {
        if process(pid).is_some_and(|one| one.users.contains(&of) && !one.ended) {
            match elsewhere(pid, depth) {
                Some((name, true)) => boxes.push(name),
                _ => outside = true,
            }
        }
    }
    if of != me {
        return (!outside).then(somewhere);
    }
    // (The only one there is, is named, so that what it does counts against it alone.)
    boxes.dedup();
    match boxes.as_slice() {
        [] => None,
        [one] => Some((one.clone(), true)),
        _ => Some(somewhere()),
    }
}

// Returns: Where the process is that connected from ``peer`` to ``server``; None when it is in this server's pid namespace,
//   or on another computer. ``budget``: how long it is looked for.
fn whereabouts(
    peer: &(String, u16),
    server: &(String, u16),
    budget: Duration,
) -> Option<Elsewhere> {
    let deadline = Instant::now() + budget;
    let depth = process(std::process::id())?.depth;
    let (inode, user) = match end(peer, server) {
        // It closed the connection or ended. Who it was cannot be told any more, and nobody waits for the answer.
        End::Here { inode: 0, .. } => return Some(somewhere()),
        End::Here { inode, user, .. } => (inode, user),
        // (A connection that stands and has no other end here comes from another computer, or from Windows to the Linux in it.)
        End::Absent => {
            let stands = matches!(end(server, peer), End::Here { stands: true, .. });
            return (!stands).then(somewhere);
        }
        End::Unknown => return hidden(None, depth),
    };
    let wanted = PathBuf::from(format!("socket:[{inode}]"));
    match holder(&wanted, depth, deadline, budget / 8) {
        Holder::Here => None,
        Holder::There(at) => Some(at),
        Holder::Hidden => hidden(Some(user), depth),
    }
}

#[pymodule(name = "peers")]
pub mod part {
    use super::*;

    // Returns: Where the process is that connected from ``peer`` to ``server`` (address and port), as (the name of its pid
    //   namespace, whether it is in a sandbox, or may be); None when it is in this server's pid namespace. The open files of
    //   the processes are looked through for ``budget`` seconds at most.
    #[pyfunction]
    fn caller(
        py: Python<'_>,
        peer: (String, u16),
        server: (String, u16),
        budget: f64,
    ) -> Option<Elsewhere> {
        let budget = Duration::try_from_secs_f64(budget).unwrap_or_default();
        py.detach(|| whereabouts(&peer, &server, budget))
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
            let found = listed(&plain.0, &plain.1);
            let held = |end: &End| {
                matches!(
                    end,
                    End::Here {
                        inode: 1..,
                        stands: true,
                        ..
                    }
                )
            };
            assert!(held(&found), "{bound}: {found:?}");
            assert_eq!(asked(&ends.0, &ends.1), Some(found), "{bound}");
            let long = Duration::from_secs(9);
            assert_eq!(whereabouts(&ends.0, &ends.1, long), None, "{bound}");
            drop(client);
            let gone = Some(somewhere());
            assert_eq!(whereabouts(&ends.0, &ends.1, long), gone, "{bound}");
        }
        let (peer, server) = (("127.0.0.1".into(), 1), ("127.0.0.1".into(), 2));
        assert_eq!(asked(&peer, &server), Some(End::Absent));
        assert_eq!(listed(&peer, &server), End::Absent);
        for odd in ["", "no address", "127.0.0.1%lo%", "::1"] {
            let found = asked(&(odd.into(), 1), &server);
            assert!(
                matches!(found, None | Some(End::Absent)),
                "{odd}: {found:?}"
            );
        }
    }
}
