// harness/platform/shared/native/src/access/peers.rs
// Purpose: Names the process at the other end of a loopback connection to Haskap's server from what the Linux
//   kernel shows of it, never from anything the caller sends: the socket table gives the caller's end of the
//   connection, /proc/<pid>/fd the process that holds it, /proc/<pid>/ns/pid whether it is in this server's pid
//   namespace. One that hides which it is counts as one in a sandbox. (macOS answers from its own tables: harness/access/peers.py.)
// Used by: harness/access/peers.py.

use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, ErrorKind};
use std::net::{IpAddr, SocketAddr, SocketAddrV6, UdpSocket};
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
    // (A server that listens on [::] names an IPv4 caller in the IPv6 form, whose own end is in the table in the other.)
    match address(ip) {
        Some(IpAddr::V4(v4)) => vec![
            format!("{}:{port:04X}", hex(&v4.octets())),
            format!("{}:{port:04X}", hex(&v4.to_ipv6_mapped().octets())),
        ],
        Some(IpAddr::V6(v6)) => vec![format!("{}:{port:04X}", hex(&v6.octets()))],
        None => Vec::new(),
    }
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
    // A socket: its inode (0: its process closed it, or ended), the user who made it, whether the connection stands, and
    // the number of the control group its process was in when it made it (0: not told).
    Here {
        inode: u64,
        user: u32,
        stands: bool,
        group: u64,
    },
    // None: its process is gone, or it is on another computer.
    Absent,
    // That cannot be asked here.
    Unknown,
}

// The number of a connection's state while it stands (TCP_ESTABLISHED).
const STANDS: u8 = 1;

// The number of the loopback network device.
const LOOPBACK: u32 = 1;

// Returns: The TCP socket whose local end is ``here`` and whose remote end is ``there``, as the kernel answers for that
//   one alone (sock_diag(7)), however many connections this computer has; None when it does not answer that. One that is
//   bound to a network device is found only when that is ``device``, one that is bound to none always.
#[cfg(target_os = "linux")]
fn asked(here: &(String, u16), there: &(String, u16), device: u32) -> Option<End> {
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
    // struct inet_diag_req_v2: every state, the two ends, the device, whatever its cookie.
    let family = u8::try_from(family.as_raw()).ok()?;
    let mut question = vec![family, TCP, 0, 0];
    question.extend(u32::MAX.to_ne_bytes());
    question.extend(&ends);
    question.extend(wide(from));
    question.extend(wide(to));
    question.extend(device.to_ne_bytes());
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
        group: group_of(answer.get(HEADER + 72..).unwrap_or_default()),
    };
    is_it.then_some(found)
}

// Returns: The number of the control group among the ``attributes`` the kernel gives a socket (struct nlattr: length, kind,
//   then the value, each from a multiple of four on); 0 where it is not there.
#[cfg(target_os = "linux")]
fn group_of(mut attributes: &[u8]) -> u64 {
    const GROUP: u16 = 21; // INET_DIAG_CGROUP_ID
    while let [a, b, c, d, ..] = *attributes {
        let length = usize::from(u16::from_ne_bytes([a, b]));
        if u16::from_ne_bytes([c, d]) == GROUP {
            let value = attributes.get(4..12).and_then(|v| v.try_into().ok());
            return value.map_or(0, u64::from_ne_bytes);
        }
        let next = length.max(4).next_multiple_of(4);
        attributes = attributes.get(next..).unwrap_or_default();
    }
    0
}

#[cfg(not(target_os = "linux"))]
fn asked(_: &(String, u16), _: &(String, u16), _: u32) -> Option<End> {
    None
}

// Returns: The numbers of this computer's network devices, the loopback one first.
fn devices() -> Vec<u32> {
    let all = names("/sys/class/net").unwrap_or_default();
    let number = |name: OsString| {
        let path = Path::new("/sys/class/net").join(name).join("ifindex");
        fs::read_to_string(path).ok()?.trim().parse().ok()
    };
    let others = all.into_iter().filter_map(number);
    std::iter::once(LOOPBACK)
        .chain(others.filter(|n| *n != LOOPBACK))
        .collect()
}

// Returns: Whether ``ip`` is an address of this computer: a socket can be bound to it. In doubt it is.
fn is_ours(ip: &str) -> bool {
    let Some(ip) = address(ip) else {
        return true;
    };
    let bound = |scope: u32| {
        let at: SocketAddr = match ip {
            IpAddr::V4(ip) => (ip, 0).into(),
            IpAddr::V6(ip) => SocketAddrV6::new(ip, 0, 0, scope).into(),
        };
        UdpSocket::bind(at).map_or_else(|why| why.kind() != ErrorKind::AddrNotAvailable, |_| true)
    };
    match ip {
        // (Such an address is one of a device, and names which.)
        IpAddr::V6(ip) if ip.is_unicast_link_local() => devices().into_iter().any(bound),
        _ => bound(0),
    }
}

// Returns: The socket whose local end is ``here`` and whose remote end is ``there``. (The tables list every connection of
//   this computer: with many thousands, which any program here can make, reading them takes longer than a lookup may.
//   So the kernel is asked for this one first: also for one its program bound to a network device, which anyone may.)
fn end(here: &(String, u16), there: &(String, u16), deadline: Instant) -> End {
    match asked(here, there, LOOPBACK) {
        Some(End::Absent) => {
            let others = devices().into_iter().skip(1);
            let found = others.map(|device| asked(here, there, device));
            let mut found = found.filter(|found| *found != Some(End::Absent));
            found.next().map_or(End::Absent, |found| {
                found.unwrap_or_else(|| listed(here, there, deadline))
            })
        }
        found => found.unwrap_or_else(|| listed(here, there, deadline)),
    }
}

// Returns: The socket whose local end is ``here`` and whose remote end is ``there`` in the kernel's tables, read until
//   ``deadline``.
fn listed(here: &(String, u16), there: &(String, u16), deadline: Instant) -> End {
    let (local, remote) = (forms(&here.0, here.1), forms(&there.0, there.1));
    let mut tells = false;
    for table in ["/proc/net/tcp", "/proc/net/tcp6"] {
        let Ok(table) = File::open(table) else {
            continue;
        };
        let lines = BufReader::new(table).lines().skip(1).map_while(Result::ok);
        for (n, line) in lines.enumerate() {
            if n % 256 == 255 && Instant::now() > deadline {
                return End::Unknown;
            }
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
                    group: 0,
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

// The processes of this computer as they are before the holder of a socket is looked for. (What is in a sandbox could end
// while it is looked for, and then nothing would tell of it.)
struct All {
    here: Vec<u32>,
    // Those in another pid namespace.
    there: Vec<u32>,
    // Those of which it cannot be read: another user's, and what forbids to be looked into.
    closed: Vec<u32>,
    // Whether one of ``there`` is in a sandbox.
    boxed: bool,
}

// Returns: The processes; None when they could not all be listed before ``deadline``.
fn all(mine: Option<&str>, depth: usize, deadline: Instant) -> Option<All> {
    let mut all = All {
        here: Vec::new(),
        there: Vec::new(),
        closed: Vec::new(),
        boxed: false,
    };
    for pid in numbers("/proc") {
        if Instant::now() > deadline {
            return None;
        }
        match namespace(pid) {
            Some(space) if Some(space.as_str()) == mine => all.here.push(pid),
            Some(_) => {
                all.boxed = all.boxed || elsewhere(pid, depth).is_some_and(|(_, boxed)| boxed);
                all.there.push(pid);
            }
            None => all.closed.push(pid),
        }
    }
    Some(all)
}

// Where the kernel shows the control groups (cgroup v2).
#[cfg(target_os = "linux")]
const GROUPS: &str = "/sys/fs/cgroup";

// What the control group that a socket was made in tells of who made it.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Group {
    // All in it are in this server's pid namespace, and one of them, the socket's user's, forbids to be looked into: it
    // may be that one, and none in a sandbox.
    Outside,
    // None in it forbids to be looked into, so if none shows that it has the socket, whoever made it is gone; or there is
    // a sandbox in it.
    Boxed,
    // Neither is known.
    Untold,
}

// Returns: Whether ``number`` tells which control group: not that of the one all others are in (a kernel that does not keep a
//   socket's group names that one), nor any on a computer with more than one tree of groups, each of which has numbers of
//   its own.
#[cfg(target_os = "linux")]
fn tells(number: u64) -> bool {
    const CGROUP2: u64 = 0x6367_7270;
    let kind = rustix::fs::statfs(GROUPS).map(|of| u64::try_from(of.f_type));
    let is_root = number == 0 || inode(Path::new(GROUPS)).is_none_or(|root| root == number);
    !is_root && matches!(kind, Ok(Ok(CGROUP2)))
}

#[cfg(target_os = "linux")]
fn inode(folder: &Path) -> Option<u64> {
    use std::os::unix::fs::MetadataExt;
    Some(fs::metadata(folder).ok()?.ino())
}

// Returns: Whether process ``pid`` is in control group ``number``, or that cannot be told.
#[cfg(target_os = "linux")]
fn is_in(pid: u32, number: u64) -> bool {
    let own = || {
        let all = fs::read_to_string(format!("/proc/{pid}/cgroup")).ok()?;
        let path = all.lines().find_map(|line| line.strip_prefix("0::/"))?;
        inode(&Path::new(GROUPS).join(path))
    };
    !tells(number) || own() == Some(number)
}

#[cfg(not(target_os = "linux"))]
fn is_in(_: u32, _: u64) -> bool {
    true
}

// Returns: The processes in control group ``number`` and in those in it, looked for until ``deadline``: none once the group is
//   gone. None where it cannot be told (tells).
#[cfg(target_os = "linux")]
fn group(number: u64, deadline: Instant) -> Option<Vec<u32>> {
    use std::os::unix::fs::DirEntryExt;

    if !tells(number) {
        return None;
    }
    let mut left = vec![PathBuf::from(GROUPS)];
    while let Some(folder) = left.pop() {
        for one in fs::read_dir(folder).into_iter().flatten().flatten() {
            if Instant::now() > deadline {
                return None;
            }
            if one.file_type().is_ok_and(|t| t.is_dir()) {
                if one.ino() == number {
                    return members(&one.path());
                }
                left.push(one.path());
            }
        }
    }
    // (Only the group all are in has no such file. Where another one is the first to be seen, as in a container, it may be
    // outside that.)
    let all_seen = !Path::new(GROUPS).join("cgroup.events").exists();
    all_seen.then(Vec::new)
}

#[cfg(not(target_os = "linux"))]
fn group(_: u64, _: Instant) -> Option<Vec<u32>> {
    None
}

// Returns: The processes in the control group at ``folder`` and in those in it (a sandbox may be let divide its own); None
//   when one cannot be read.
#[cfg(target_os = "linux")]
fn members(folder: &Path) -> Option<Vec<u32>> {
    let mut all = Vec::new();
    let mut left = vec![folder.to_path_buf()];
    while let Some(folder) = left.pop() {
        for pid in fs::read_to_string(folder.join("cgroup.procs"))
            .ok()?
            .lines()
        {
            // (0: one that is in no namespace to be seen from here.)
            all.push(pid.parse().ok().filter(|pid| *pid != 0)?);
        }
        for one in fs::read_dir(folder).ok()?.flatten() {
            if one.file_type().ok()?.is_dir() {
                left.push(one.path());
            }
        }
    }
    Some(all)
}

// Returns: Whether process ``pid`` forbids to be looked into. (One that is just ending has nothing to look into, which is
//   something else.)
fn forbids(pid: u32) -> bool {
    let no = |why: std::io::Error| why.kind() == ErrorKind::PermissionDenied;
    fs::read_link(format!("/proc/{pid}/ns/pid")).is_err_and(no)
        || fs::read_dir(format!("/proc/{pid}/fd")).is_err_and(no)
}

// Returns: Whether this server started process ``pid``, or what did: what watches over a run may forbid it too, and is not the
//   person's.
fn is_own(pid: u32) -> bool {
    let (mut at, me) = (pid, std::process::id());
    for _ in 0..MAX_DEPTH {
        match process(at) {
            Some(one) if one.parent == me => return true,
            Some(one) if one.parent > 1 => at = one.parent,
            _ => return false,
        }
    }
    false
}

// Returns: Whether there is a process ``pid`` of this server's user, which /proc may not show (mounted with hidepid, it has none
//   that forbids to be looked into).
#[cfg(target_os = "linux")]
fn is_there(pid: u32) -> bool {
    let pid = i32::try_from(pid)
        .ok()
        .and_then(rustix::process::Pid::from_raw);
    pid.is_some_and(|pid| rustix::process::test_kill_process(pid).is_ok())
}

#[cfg(not(target_os = "linux"))]
fn is_there(_: u32) -> bool {
    false
}

// Returns: What control group ``number`` tells of who made a socket of ``user`` in it. The kernel names the group whatever a
//   program forbids, and none in a sandbox can leave its own (but for one it makes in it). That all in it are outside is
//   not enough: one in a sandbox can hand the socket on, in a message nobody took yet, and end.
fn told_by(number: u64, user: u32, depth: usize, deadline: Instant) -> Group {
    let Some(all) = group(number, deadline) else {
        return Group::Untold;
    };
    let (mut outside, mut hides, mut boxed) = (true, false, false);
    for pid in all {
        if Instant::now() > deadline {
            return Group::Untold;
        }
        let Some(one) = process(pid) else {
            // (Whether that one is in a sandbox is not told.)
            if is_there(pid) {
                (outside, hides) = (false, true);
            }
            continue;
        };
        let is_here = one.depth <= depth;
        outside = outside && is_here;
        boxed = boxed || !is_here && elsewhere(pid, depth).is_some_and(|(_, boxed)| boxed);
        let may_be = one.users.contains(&user) && !one.ended;
        hides = hides || may_be && forbids(pid) && !is_own(pid);
    }
    match hides && !boxed {
        false => Group::Boxed,
        true if outside => Group::Outside,
        true => Group::Untold,
    }
}

// Who holds a socket: a process here, one elsewhere, or none whose open files show it. The first two with whether that one is in
// the control group in which the socket was made: another was given it, by one that may hide that it has it too.
enum Holder {
    Here(bool),
    There(Elsewhere, bool),
    Hidden,
}

// Returns: Who of ``all`` holds the socket ``wanted``, made in control group ``number``, looked for until ``deadline`` among the
//   processes of this server's namespace and for ``more`` after that among the others: one in a sandbox that holds it too is the
//   one that is told.
fn holder(
    wanted: &Path,
    number: u64,
    (all, depth): (&All, usize),
    deadline: Instant,
    more: Duration,
) -> Holder {
    let mut held = None;
    for pid in all.here.iter().copied() {
        if Instant::now() > deadline {
            break;
        }
        if holds(pid, wanted, deadline) {
            held = Some(is_in(pid, number));
            if held == Some(true) {
                LAST.store(pid, Relaxed);
                break;
            }
        }
    }
    let (until, mut other) = (deadline + more, None);
    for pid in all.there.iter().copied() {
        if Instant::now() <= until
            && holds(pid, wanted, until)
            && let Some(at) = elsewhere(pid, depth)
        {
            if at.1 {
                return Holder::There(at, true);
            }
            other = Some(Holder::There(at, is_in(pid, number)));
        }
    }
    held.map(Holder::Here).or(other).unwrap_or(Holder::Hidden)
}

// Returns: Where a caller is that no open file shows, by the ``user`` who made its socket (``me``: this server's): in a
//   sandbox if it can be in one; and whether that is sure. What runs in one has many ways to hide what it holds (it forbids
//   to be looked into, leaves the socket in a message nobody took, waits on one it closed, takes up the time), so as long
//   as a sandbox of this server's user is there, it may be in that one. (Which, is not told: what it does must not count
//   against that one.) Without one it may have been in one that ended, unless the group it was ``made_in`` has a program
//   that may be it, or is not known. Another user's processes are hidden always (root's, as a gateway is): it is one of them unless none
//   is here.
fn hidden(
    user: u32,
    me: u32,
    all: &All,
    made_in: Group,
    depth: usize,
) -> (Option<Elsewhere>, bool) {
    if user != me {
        let others = all.closed.iter().chain(&all.there).chain(&all.here);
        let mut outside = others.filter(|pid| {
            let is_its = process(**pid).is_some_and(|one| one.users.contains(&user) && !one.ended);
            is_its && !elsewhere(**pid, depth).is_some_and(|(_, boxed)| boxed)
        });
        return (outside.next().is_none().then(somewhere), true);
    }
    if made_in == Group::Boxed {
        return (Some(somewhere()), true);
    }
    let (mut boxed, mut ended) = (all.boxed, false);
    for pid in all.closed.iter().take_while(|_| !all.boxed) {
        match process(*pid) {
            // (It was there when this began: it may have been one.)
            None => ended = true,
            Some(one) if one.users.contains(&me) => {
                ended = ended || one.ended;
                boxed = boxed || elsewhere(*pid, depth).is_some_and(|(_, boxed)| boxed);
            }
            _ => (),
        }
    }
    ((boxed || ended).then(somewhere), boxed || !ended)
}

// Returns: Whether the connection from ``there`` to this server's end ``here`` stands.
fn stands(here: &(String, u16), there: &(String, u16), deadline: Instant) -> bool {
    matches!(end(here, there, deadline), End::Here { stands: true, .. })
}

// Returns: Where the process is that connected from ``peer`` to ``server``; None when it is in this server's pid namespace,
//   or on another computer; and whether all that was to be looked at was. ``budget``: how long it is looked for, all in all.
fn whereabouts(
    peer: &(String, u16),
    server: &(String, u16),
    budget: Duration,
) -> (Option<Elsewhere>, bool) {
    let start = Instant::now();
    let (until, more) = (start + budget, budget / 8);
    let deadline = until - more;
    let Some(one) = process(std::process::id()) else {
        return (None, true);
    };
    let (depth, me) = (one.depth, one.users.get(1).copied().unwrap_or_default());
    let mut tells = true;
    let mut number = 0;
    let (wanted, user) = match end(peer, server, deadline) {
        // It closed the connection or ended. Who it was cannot be told any more, and nobody waits for the answer.
        End::Here { inode: 0, .. } => return (Some(somewhere()), true),
        End::Here {
            inode, user, group, ..
        } => {
            number = group;
            (Some(format!("socket:[{inode}]")), user)
        }
        End::Absent if !stands(server, peer, deadline) => return (Some(somewhere()), true),
        // (By its address it has another end here, which hides: or it is Windows, which calls the Linux in it from that
        // one's own address. Without one here it is on another computer.)
        End::Absent if is_ours(&peer.0) => (None, me),
        End::Absent => return (None, true),
        End::Unknown => {
            tells = false;
            (None, me)
        }
    };
    let wanted = wanted.map(PathBuf::from);
    let mine = namespace(std::process::id());
    if let Some(wanted) = &wanted {
        // (This one and the one found last, before all are listed: a crowd of others does not keep them waiting.)
        let first = [std::process::id(), LAST.load(Relaxed)];
        let is_it = |pid: &u32| {
            namespace(*pid) == mine && holds(*pid, wanted, deadline) && is_in(*pid, number)
        };
        if mine.is_some() && first.iter().any(is_it) {
            return (None, true);
        }
    }
    // (One that ended meanwhile is in no group any more: then the connection is closed.)
    let made_in = told_by(number, user, depth, deadline);
    if made_in == Group::Outside && stands(server, peer, deadline) {
        return (None, true);
    }
    let Some(all) = all(mine.as_deref(), depth, deadline) else {
        return (Some(somewhere()), false);
    };
    let found = wanted.map_or(Holder::Hidden, |wanted| {
        holder(&wanted, number, (&all, depth), deadline, more)
    });
    let (found, is_sure) = match found {
        // (One that got it from a sandbox, which may hide its own: made_in tells whether there can have been one.)
        Holder::Here(false) | Holder::There(_, false) if made_in == Group::Boxed => {
            (Some(somewhere()), true)
        }
        Holder::Here(_) => (None, true),
        Holder::There(at, _) => (Some(at), true),
        Holder::Hidden => match hidden(user, me, &all, made_in, depth) {
            // (A sandbox that ended before all were listed: then the connection is closed.)
            (None, _) if tells && !stands(server, peer, until) => (Some(somewhere()), true),
            found => found,
        },
    };
    (found, is_sure && Instant::now() <= deadline)
}

#[pymodule(name = "peers")]
pub mod part {
    use super::*;

    // Returns: Where the process is that connected from ``peer`` to ``server`` (address and port), as (the name of its pid
    //   namespace, whether it is in a sandbox, or may be), None when it is in this server's pid namespace; and whether the
    //   ``budget`` in seconds was enough to look at all there is: what is told in haste may be otherwise the next time.
    #[pyfunction]
    fn caller(
        py: Python<'_>,
        peer: (String, u16),
        server: (String, u16),
        budget: f64,
    ) -> (Option<Elsewhere>, bool) {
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
        let long = Duration::from_secs(9);
        let later = Instant::now() + long;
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
            let found = listed(&plain.0, &plain.1, later);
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
            assert_eq!(listed(&ends.0, &ends.1, later), found, "{bound}");
            let told = asked(&ends.0, &ends.1, LOOPBACK).map(|end| match end {
                End::Here {
                    inode,
                    user,
                    stands,
                    ..
                } => End::Here {
                    inode,
                    user,
                    stands,
                    group: 0,
                },
                end => end,
            });
            assert_eq!(told, Some(found), "{bound}");
            assert_eq!(whereabouts(&ends.0, &ends.1, long), (None, true), "{bound}");
            drop(client);
            let gone = (Some(somewhere()), true);
            assert_eq!(whereabouts(&ends.0, &ends.1, long), gone, "{bound}");
        }
        for (ip, ours) in [("127.0.0.9", true), ("192.0.2.1", false), ("", true)] {
            assert_eq!(is_ours(ip), ours, "{ip}");
        }
        let (peer, server) = (("127.0.0.1".into(), 1), ("127.0.0.1".into(), 2));
        assert_eq!(asked(&peer, &server, LOOPBACK), Some(End::Absent));
        assert_eq!(listed(&peer, &server, later), End::Absent);
        for odd in ["", "no address", "127.0.0.1%lo%", "::1"] {
            let found = asked(&(odd.into(), 1), &server, LOOPBACK);
            assert!(
                matches!(found, None | Some(End::Absent)),
                "{odd}: {found:?}"
            );
        }
    }
}
