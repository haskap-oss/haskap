// harness/platform/shared/native/src/subscription/kimi_server.rs
// Purpose: Of Haskap's own Kimi Code CLI server: what of the CLI's configuration stays, and, on Linux, which loopback
//   ports the server's processes listen on and whether it is one of them that answers a connection (/proc), so that its
//   token goes to no other program. (macOS and Windows answer from their own tables: harness/platform.)
// Used by: harness/subscription/kimi_server.py and harness/providers/kimi_usage.py, through
//   harness/platform/shared/native/src/lib.rs.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::fs;
use std::time::{Duration, Instant};

use pyo3::prelude::*;

use crate::py::is_space;
use crate::subscription::split_lines;

// The tables and keys taken out: what would add instructions, agents, skills, plugins, hooks, MCP servers or permission
// rules to what Haskap gives the CLI. ``identity`` too: its ``slug`` changes the CLI's User-Agent product token, and Kimi
// counts an altered client identity as a violation (docs/models/providers-policy.md); the CLI always sends its own.
const TABLES_REMOVED: [&str; 9] = [
    "tools",
    "mcp",
    "hooks",
    "plugins",
    "permission",
    "agents",
    "skills",
    "identity",
    "services",
];
const KEYS_REMOVED: [&str; 4] = [
    "extra_agent_dirs",
    "extra_skill_dirs",
    "telemetry",
    "default_permission_mode",
];
// The CLI's loop settings, written by Haskap whatever was there before.
const LOOP_CONTROL: &str = "loop_control";

// Returns: config.toml ``text`` without the tables and keys Haskap does not allow, telemetry off, the CLI's own sections
//   kept, and then Haskap's: the tools ``enabled`` (as JSON), its search hook (``hook``) and its loop settings
//   (``compaction``, none: the CLI's own).
#[pyfunction]
fn config_text(text: &str, enabled: &str, hook: Vec<String>, compaction: Vec<String>) -> String {
    let mut head = Vec::new();
    let mut kept: Vec<&str> = Vec::new();
    // Whether the lines read now stay; None before the first table.
    let mut stays = None;
    for line in split_lines(text) {
        let bare = line.trim_matches(is_space);
        if bare.starts_with('[') && !bare.starts_with("[ ") {
            let named = bare.trim_matches(['[', ']', ' ']);
            let table = named.split('.').next().unwrap_or(named).trim_matches('"');
            stays = Some(!TABLES_REMOVED.contains(&table) && table != LOOP_CONTROL);
        }
        match stays {
            None => {
                let key = line.split('=').next().unwrap_or(line);
                if !KEYS_REMOVED.contains(&key.trim_matches(is_space)) && !bare.is_empty() {
                    head.push(line);
                }
            }
            Some(true) => kept.push(line),
            Some(false) => (),
        }
    }
    while kept
        .last()
        .is_some_and(|line| line.trim_matches(is_space).is_empty())
    {
        kept.pop();
    }
    let enabled = format!("enabled = {enabled}");
    let loop_table = format!("[{LOOP_CONTROL}]");
    let mut out = vec!["telemetry = false"];
    out.extend(head);
    out.push("");
    out.extend(kept);
    out.extend(["", "[tools]", &enabled, ""]);
    out.extend(hook.iter().map(String::as_str));
    if !compaction.is_empty() {
        out.push(&loop_table);
        out.extend(compaction.iter().map(String::as_str));
        out.push("");
    }
    out.join("\n")
}

// ---- which process answers (Linux)

// Returns: Process ``pid`` and those below it the kernel names as children right now: a few files read, but one started or
//   ended meanwhile may be missed, and a kernel built without that list names none.
fn quick_tree(pid: i64) -> HashSet<i64> {
    let (mut seen, mut left) = (HashSet::new(), vec![pid]);
    while let Some(one) = left.pop() {
        if !seen.insert(one) {
            continue;
        }
        for thread in fs::read_dir(format!("/proc/{one}/task"))
            .into_iter()
            .flatten()
            .flatten()
        {
            let named = fs::read_to_string(thread.path().join("children")).unwrap_or_default();
            left.extend(
                named
                    .split_ascii_whitespace()
                    .filter_map(|child| child.parse::<i64>().ok()),
            );
        }
    }
    seen
}

// Returns: Process ``pid`` and every one below it, found among all there are.
fn tree(pid: i64) -> std::io::Result<HashSet<i64>> {
    let mut children: HashMap<i64, Vec<i64>> = HashMap::new();
    for entry in fs::read_dir("/proc")? {
        let name = entry?.file_name();
        let Some(one) = name.to_str().and_then(|name| name.parse::<i64>().ok()) else {
            continue;
        };
        // (One that is gone is passed over. Its program's name may be no text: Linux cuts one at 15 bytes, also in the middle
        // of a letter.)
        let Ok(stat) = fs::read(format!("/proc/{one}/stat")) else {
            continue;
        };
        let after = stat.rsplit(|b| *b == b')').next().unwrap_or_default();
        let after = String::from_utf8_lossy(after);
        let parent = after.split_ascii_whitespace().nth(1);
        if let Some(parent) = parent.and_then(|parent| parent.parse().ok()) {
            children.entry(parent).or_default().push(one);
        }
    }
    let (mut seen, mut left) = (HashSet::new(), vec![pid]);
    while let Some(one) = left.pop() {
        if seen.insert(one) {
            left.extend(children.get(&one).into_iter().flatten());
        }
    }
    Ok(seen)
}

// Returns: The inodes of the sockets processes ``pids`` hold open.
fn sockets(pids: &HashSet<i64>) -> HashSet<u64> {
    let mut found = HashSet::new();
    for pid in pids {
        let Ok(open) = fs::read_dir(format!("/proc/{pid}/fd")) else {
            continue;
        };
        for link in open
            .flatten()
            .filter_map(|fd| fs::read_link(fd.path()).ok())
        {
            let inode: Option<u64> = link.to_str().and_then(|link| {
                link.strip_prefix("socket:[")?
                    .strip_suffix(']')?
                    .parse()
                    .ok()
            });
            found.extend(inode);
        }
    }
    found
}

// Returns: The port of ``address`` (hex, as /proc/net/tcp and tcp6 write it) when it is a loopback one, 127.0.0.0/8 or ::1,
//   an IPv4 one written as IPv6 too.
fn loopback(address: &str) -> Option<u16> {
    let (host, port) = address.split_once(':')?;
    let port = u16::from_str_radix(port, 16).ok()?;
    let word = |n: usize| {
        let part = host.get(n * 8..n * 8 + 8)?;
        u32::from_str_radix(part, 16).ok().map(u32::to_le_bytes)
    };
    let here = match host.len() {
        8 => word(0)?[0] == 127,
        32 => {
            let words = [word(0)?, word(1)?, word(2)?, word(3)?];
            let start = words[0] == [0; 4] && words[1] == [0; 4];
            start
                && (words[2] == [0, 0, 0xFF, 0xFF] && words[3][0] == 127
                    || words[2] == [0; 4] && words[3] == [0, 0, 0, 1])
        }
        _ => false,
    };
    here.then_some(port)
}

// A row of the kernel's TCP tables.
struct Row<'a> {
    local: &'a str,
    remote: &'a str,
    state: &'a str,
    inode: u64,
}

// Calls ``each`` with the rows of both tables until it returns something.
fn rows<T>(mut each: impl FnMut(Row<'_>) -> Option<T>) -> Option<T> {
    for table in ["/proc/net/tcp", "/proc/net/tcp6"] {
        let Ok(all) = fs::read_to_string(table) else {
            continue;
        };
        for line in all.lines().skip(1) {
            let mut fields = line.split_ascii_whitespace().skip(1);
            let (Some(local), Some(remote), Some(state)) =
                (fields.next(), fields.next(), fields.next())
            else {
                continue;
            };
            let Some(inode) = fields.nth(5).and_then(|inode| inode.parse().ok()) else {
                continue;
            };
            let row = Row {
                local,
                remote,
                state,
                inode,
            };
            if let Some(found) = each(row) {
                return Some(found);
            }
        }
    }
    None
}

// Returns: The loopback ports one of processes ``pids`` listens on.
fn ports_of(pids: &HashSet<i64>) -> BTreeSet<u16> {
    let mine = sockets(pids);
    let mut ports = BTreeSet::new();
    rows(|row| -> Option<()> {
        if row.state == "0A" && mine.contains(&row.inode) {
            ports.extend(loopback(row.local));
        }
        None
    });
    ports
}

// Returns: The loopback ports a process of ``pid``'s tree listens on, in order.
#[pyfunction]
fn listening_ports(py: Python<'_>, pid: i64) -> PyResult<Vec<u16>> {
    let found = py.detach(|| -> std::io::Result<_> {
        let ports = ports_of(&quick_tree(pid));
        if ports.is_empty() {
            return Ok(ports_of(&tree(pid)?).into_iter().collect());
        }
        Ok(ports.into_iter().collect())
    });
    Ok(found?)
}

// Returns: The inode of the server's end of the loopback connection from ``client_port`` to ``server_port``, once the
//   server has accepted it.
fn accepted(server_port: u16, client_port: u16) -> Option<u64> {
    rows(|row| {
        let ours = row.inode != 0
            && loopback(row.local) == Some(server_port)
            && loopback(row.remote) == Some(client_port);
        ours.then_some(row.inode)
    })
}

// Returns: Whether a process of ``pid``'s tree holds the server's end of that connection, waited for up to ``wait``
//   seconds; None when nothing there names its end.
#[pyfunction]
fn owned(
    py: Python<'_>,
    server_port: u16,
    client_port: u16,
    pid: i64,
    wait: f64,
) -> PyResult<Option<bool>> {
    let found = py.detach(|| -> std::io::Result<_> {
        let end = Instant::now() + Duration::from_secs_f64(wait.clamp(0.0, 60.0));
        loop {
            if let Some(inode) = accepted(server_port, client_port) {
                // (Never "another program's" by the quick look alone.)
                let ours = sockets(&quick_tree(pid)).contains(&inode)
                    || sockets(&tree(pid)?).contains(&inode);
                return Ok(Some(ours));
            }
            if Instant::now() >= end {
                return Ok(None);
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    });
    Ok(found?)
}

// Returns: Process ``pid`` and every one below it.
#[pyfunction(name = "tree")]
fn all_below(py: Python<'_>, pid: i64) -> PyResult<HashSet<i64>> {
    Ok(py.detach(|| tree(pid))?)
}

// What harness/subscription/kimi_server.py calls.
#[pymodule(name = "kimi_server")]
pub mod part {
    #[pymodule_export]
    const LOOP_CONTROL: &str = super::LOOP_CONTROL;
    #[pymodule_export]
    use super::{all_below, config_text, listening_ports, owned};
}

#[cfg(test)]
mod tests {
    use super::*;

    // Haskap's token goes only to an address of this computer itself, in either of the kernel's spellings.
    #[test]
    fn only_this_computers_own_addresses_count_as_loopback() {
        assert_eq!(loopback("0100007F:1F90"), Some(8080));
        assert_eq!(loopback("0101A8C0:1F90"), None);
        assert_eq!(loopback("00000000000000000000000001000000:0050"), Some(80));
        assert_eq!(loopback("0000000000000000FFFF00000100007F:0050"), Some(80));
        assert_eq!(loopback("0000000000000000FFFF00000101A8C0:0050"), None);
        assert_eq!(loopback("00000000:0050"), None);
        assert_eq!(loopback("000000000000000000000000:0050"), None);
        assert_eq!(loopback("no address"), None);
    }
}
