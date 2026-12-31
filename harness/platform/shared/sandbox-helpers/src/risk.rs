// harness/platform/shared/sandbox-helpers/src/risk.rs
// Purpose: adapters/_shared/injail/risk_client.py's ask() and ask_with_note(), byte for byte:
//   one JSON line to the run's risk socket (HASKAP_RISK_SOCKET), read back until a newline or
//   64 KiB in 4096-byte receives, the first line parsed as json.loads parses bytes. Every
//   OSError or ValueError on the way is (False, "Haskap's safety check did not answer
//   (<its type>)."); anything else (RecursionError from an answer nested past Python's stack)
//   is raised, as Python lets it through.
// Used by: pretooluse.rs, checked_shell.rs, hook_check.rs.

use crate::json::{self, Value};
use crate::pyenv::PyEnv;
use crate::pyerr::{PyErr, PyResult};
use crate::pystr::{self, S};
use crate::sock;

const MAX_ANSWER: usize = 64 * 1024;
pub const TIMEOUT: f64 = 90.0;

// The outcome of one question: (allowed, reason, note).
pub type Answer = (bool, S, S);

// Returns: The answer's first line, received as risk_client receives it.
fn exchange(where_: &[u32], request: &[u32], timeout: f64) -> PyResult<Vec<u8>> {
    exchange_with(where_, timeout, || Ok(request.to_vec()))
}

// Returns: As exchange does, the request made once the service has been reached (claude_shell.rs, whose
//   original does so).
pub fn exchange_with(where_: &[u32], timeout: f64, request: impl FnOnce() -> PyResult<S>)
                     -> PyResult<Vec<u8>> {
    let path = pystr::encode_surrogateescape(where_)
        .map_err(|_| PyErr::new("UnicodeEncodeError", ""))?;
    if path.contains(&0) {
        return Err(PyErr::new("ValueError", "embedded null byte"));
    }
    let s = sock::connect(&path, timeout)?;
    // json.dumps(...) is ASCII, so .encode() cannot fail.
    let mut line: Vec<u8> = request()?.iter().map(|&c| c as u8).collect();
    line.push(b'\n');
    s.sendall(&line)?;
    let mut data = Vec::new();
    while !data.contains(&b'\n') && data.len() < MAX_ANSWER {
        let chunk = s.recv(4096)?;
        if chunk.is_empty() {
            break;
        }
        data.extend_from_slice(&chunk);
    }
    drop(s);
    let first = match data.iter().position(|&b| b == b'\n') {
        Some(i) => data[..i].to_vec(),
        None => data,
    };
    Ok(first)
}

// Returns: risk_client.ask (``notes`` false: (allowed, reason, "")) or ask_with_note (``notes``
//   true) for ``command`` run in ``cwd``. Errors: what Python lets through (see the header).
pub fn ask(env: &PyEnv, command: &[u32], cwd: &[u32], notes: bool, timeout: f64)
           -> PyResult<Answer> {
    let where_ = env.get_s("HASKAP_RISK_SOCKET").unwrap_or_default();
    if where_.is_empty() {
        return Ok((false, pystr::s("Haskap's safety check is not reachable from this sandbox."),
                   S::new()));
    }
    let mut req = vec![(pystr::s("command"), Value::Str(command.to_vec())),
                       (pystr::s("cwd"), Value::Str(cwd.to_vec()))];
    if notes {
        req.push((pystr::s("notes"), Value::Bool(true)));
    }
    let request = json::dumps(&Value::Obj(req), true)?;
    let answer = exchange(&where_, &request, timeout).and_then(|first| {
        json::loads_bytes(if first.is_empty() { b"{}" } else { &first })
    });
    let answer = match answer {
        Ok(a) => a,
        Err(e) if e.is_oserror() || e.is_valueerror() => {
            let mut why = pystr::s("Haskap's safety check did not answer (");
            pystr::push(&mut why, e.name);
            pystr::push(&mut why, ").");
            return Ok((false, why, S::new()));
        }
        Err(e) => return Err(e),
    };
    let allowed = match (&answer, json::get_s(&answer, "allowed")) {
        (Value::Obj(_), Ok(Value::Bool(b))) => b,
        _ => {
            return Ok((false, pystr::s(
                "Haskap's safety check answered in a shape it does not know."), S::new()));
        }
    };
    let reason = json::str_of(json::or(&json::get_s(&answer, "reason")?,
                                       &Value::Str(S::new())))?;
    let note = if notes && allowed {
        json::str_of(json::or(&json::get_s(&answer, "note")?, &Value::Str(S::new())))?
    } else {
        S::new()
    };
    Ok((allowed, reason, note))
}
