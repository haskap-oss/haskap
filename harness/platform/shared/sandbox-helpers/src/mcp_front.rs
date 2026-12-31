// harness/platform/shared/sandbox-helpers/src/mcp_front.rs
// Purpose: Stands in front of Haskap's MCP servers in a jail (adapters/_shared/injail/
//   haskap_web_mcp.py and haskap_ask_mcp.py, whose headers say what they do) until one of their tools
//   is called. An agent starts every server it is given as it starts, and most are never called: a
//   Python kept waiting holds 6 MB for the whole session, this 0.3. It answers what every client asks
//   first (initialize, tools/list, ping, and a method the script has not) with the script's own answers
//   (mcp_tools.rs). At the first call of a tool, and at any message it cannot read, it starts the Python
//   script, hands it that message and everything after it, and ends as it ends: every tool's work is the script's. Linux only.
// Used by: entry.rs, for `haskap-helper <injail>/haskap_web_mcp.py` and `haskap_ask_mcp.py [--team | --steps]`
//   with the script unchanged (chosen by adapters/_shared/injail/helper_bin.py).

use crate::json::{self, Value};
use crate::mcp_tools as tools;
use crate::pyenv::write_all;
use crate::pystr;

const PROTOCOL: &str = "2025-06-18";

// Returns: Whether this binary takes argument list ``args`` of script ``name`` itself. (`--ask`, a
//   question from the command line, is the script's.)
pub fn takes(name: &str, args: &[Vec<u8>]) -> bool {
    args.is_empty() || (name == "haskap_ask_mcp.py" && args.len() == 1 && (args[0] == b"--team" || args[0] == b"--steps"))
}

// Returns: The server's name and the JSON of its tools, as script ``name`` lists them.
fn server(name: &str, args: &[Vec<u8>]) -> (&'static str, String) {
    if name == "haskap_web_mcp.py" {
        let searches = std::env::var_os("HASKAP_SEARCH_URL").is_some_and(|v| !v.is_empty());
        let more = if searches { format!(", {}", tools::SEARCH) } else { String::new() };
        ("haskap-web", format!("[{}{more}]", tools::FETCH))
    } else if args.is_empty() {
        ("haskap-ask", format!("[{}, {}]", tools::ASK, tools::CANNOT))
    } else if args[0] == b"--steps" {
        ("haskap-ask", format!("[{}, {}, {}]", tools::ASK, tools::CANNOT, tools::STEP))
    } else {
        ("haskap-team", tools::TEAM.to_string())
    }
}

// The answer to a message this program answers itself: nothing for a notification or an empty line.
enum Said {
    Line(Vec<u8>),
    Nothing,
}

// Returns: The script's answer to message ``line``, or None when the script is to answer it.
fn answer(line: &[u8], name: &str, listed: &str) -> Option<Said> {
    // (A lone return ends a line for Python's text input too.)
    if line.contains(&b'\r') {
        return None;
    }
    let text = pystr::strip(&pystr::decode_strict(line)?);
    if text.is_empty() {
        return Some(Said::Nothing);
    }
    let msg = json::loads(&text).ok()?;
    let Value::Obj(_) = msg else { return None };
    let id = json::get_s(&msg, "id").ok()?;
    if let Value::Null = id {
        return Some(Said::Nothing);
    }
    let Value::Str(method) = json::get_s(&msg, "method").ok()? else { return None };
    let written = |v: &Value| String::from_utf8(pystr::encode_strict(&json::dumps(v, false).ok()?).ok()?).ok();
    let result = if method == pystr::s("initialize") {
        let asked = match json::get_s(&msg, "params").ok()? {
            Value::Null => Value::Null,
            params @ Value::Obj(_) => json::get_s(&params, "protocolVersion").ok()?,
            _ => return None,
        };
        let version = if let Value::Str(_) = asked { asked } else { Value::Str(pystr::s(PROTOCOL)) };
        let version = written(&version)?;
        format!("{{\"protocolVersion\": {version}, \"capabilities\": {{\"tools\": {{}}}}, \
                 \"serverInfo\": {{\"name\": \"{name}\", \"version\": \"1\"}}}}")
    } else if method == pystr::s("tools/list") {
        format!("{{\"tools\": {listed}}}")
    } else if method == pystr::s("ping") {
        "{}".to_string()
    } else if method == pystr::s("tools/call") {
        return None;
    } else {
        // (Claude Code asks each server "server/discover" before anything else.)
        let mut message = pystr::s("no method ");
        message.extend(&method);
        return Some(Said::Line(format!(
            "{{\"jsonrpc\": \"2.0\", \"id\": {}, \"error\": {{\"code\": -32601, \"message\": {}}}}}\n",
            written(&id)?, written(&Value::Str(message))?).into_bytes()));
    };
    let id = written(&id)?;
    Some(Said::Line(format!("{{\"jsonrpc\": \"2.0\", \"id\": {id}, \"result\": {result}}}\n").into_bytes()))
}

// Returns: What came on standard input (empty at its end, or when it cannot be read).
fn read() -> Vec<u8> {
    let mut buf = vec![0u8; 65536];
    loop {
        let n = unsafe { libc::read(0, buf.as_mut_ptr().cast(), buf.len()) };
        if n < 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EINTR) {
            continue;
        }
        buf.truncate(n.max(0) as usize);
        return buf;
    }
}

// Starts the Python script with its standard input a pipe, writes ``first`` there and then all that
// comes; its output and errors are this program's own. Ends as it ends.
fn hand_over(script: &[u8], args: &[Vec<u8>], first: &[u8]) -> ! {
    let mut pipe = [0 as libc::c_int; 2];
    let pid = unsafe {
        if libc::pipe2(pipe.as_mut_ptr(), libc::O_CLOEXEC) != 0 {
            std::process::exit(1);
        }
        libc::fork()
    };
    if pid < 0 {
        std::process::exit(1);
    }
    if pid == 0 {
        unsafe {
            // (It ends with this program, as it would have been ended itself.)
            libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL);
            libc::dup2(pipe[0], 0);
        }
        crate::entry::become_python(script, args)
    }
    let ended = unsafe {
        libc::close(pipe[0]);
        // (A script that has ended is seen by its end, not by a signal.)
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        libc::syscall(libc::SYS_pidfd_open, pid, 0) as libc::c_int
    };
    write_all(pipe[1], first);
    let mut open = true;
    loop {
        let mut on = [libc::pollfd { fd: ended, events: libc::POLLIN, revents: 0 },
                      libc::pollfd { fd: if open { 0 } else { -1 }, events: libc::POLLIN, revents: 0 }];
        if unsafe { libc::poll(on.as_mut_ptr(), 2, -1) } < 0 {
            continue;
        }
        if on[1].revents != 0 {
            let got = read();
            if got.is_empty() {
                unsafe { libc::close(pipe[1]) };
                open = false;
            } else {
                write_all(pipe[1], &got);
            }
        }
        if on[0].revents != 0 || ended < 0 && !open {
            break;
        }
    }
    let mut status = 0;
    unsafe { libc::waitpid(pid, &mut status, 0) };
    std::process::exit(if libc::WIFEXITED(status) { libc::WEXITSTATUS(status) } else { 128 + libc::WTERMSIG(status) })
}

// The server: one message per line on standard input until it ends, or the script takes over.
pub fn run(script: &[u8], name: &str, args: &[Vec<u8>]) -> ! {
    json::shallow();
    let (called, listed) = server(name, args);
    let mut held: Vec<u8> = Vec::new();
    loop {
        let got = read();
        let last = got.is_empty();
        held.extend_from_slice(&got);
        loop {
            let end = match held.iter().position(|&b| b == b'\n') {
                Some(i) => i,
                None if last && !held.is_empty() => held.len(),
                None => break,
            };
            match answer(&held[..end], called, &listed) {
                Some(Said::Line(out)) => write_all(1, &out),
                Some(Said::Nothing) => {}
                None => hand_over(script, args, &held),
            }
            held.drain(..(end + 1).min(held.len()));
        }
        if last {
            std::process::exit(0);
        }
    }
}
