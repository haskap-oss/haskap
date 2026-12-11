// native/helpers/src/meter.rs
// Purpose: adapters/_shared/injail/meter_hook.py, step for step: reads the hook's JSON, finds the
//   session's transcripts (its own, every sub-agent's beside it by Python's glob, and the one a
//   SubagentStop names), tallies each assistant message's id, usage and model from them (read
//   as UTF-8 with errors="replace" and universal newlines, as open() reads them), and sends the
//   tally to Haskap's meter in one JSON line, exactly as json.dumps writes it. Anything that
//   raises in the original (a transcript line that is JSON but not an object, a path no
//   directory listing can take, a value nested past Python's stack) ends it there, quietly.
//   It prints nothing and always exits 0.
// Used by: main.rs, for `haskap-helper <injail>/meter_hook.py <meter socket>`.

use crate::json::{self, Value};
use crate::pyenv::{self, PyEnv};
use crate::pyerr::{PyErr, PyResult};
use crate::pystr::{self, S};
use crate::sock;
use std::os::unix::ffi::OsStrExt;

// Returns: ``text`` as a filesystem path, as os.fsencode makes it. Errors: ValueError for an
//   embedded NUL or a surrogate it cannot encode (UnicodeEncodeError is one).
fn fspath(text: &[u32]) -> PyResult<std::path::PathBuf> {
    let b = pystr::encode_surrogateescape(text)
        .map_err(|_| PyErr::new("UnicodeEncodeError", ""))?;
    if b.contains(&0) {
        return Err(PyErr::new("ValueError", "embedded null byte"));
    }
    Ok(std::path::PathBuf::from(std::ffi::OsStr::from_bytes(&b)))
}

// Returns: os.path.isfile(``p``).
fn isfile(p: &[u32]) -> bool {
    fspath(p).map(|p| std::fs::metadata(p).map(|m| m.is_file()).unwrap_or(false))
        .unwrap_or(false)
}

// Returns: os.path.isdir(``p``).
fn isdir(p: &[u32]) -> bool {
    fspath(p).map(|p| std::fs::metadata(p).map(|m| m.is_dir()).unwrap_or(false))
        .unwrap_or(false)
}

// Returns: os.path.lexists(``p``).
fn lexists(p: &[u32]) -> bool {
    fspath(p).map(|p| std::fs::symlink_metadata(p).is_ok()).unwrap_or(false)
}

// Returns: os.path.join(``a``, ``b``).
fn join(a: &[u32], b: &[u32]) -> S {
    if b.first() == Some(&0x2F) {
        return b.to_vec();
    }
    let mut out = a.to_vec();
    if !out.is_empty() && out.last() != Some(&0x2F) {
        out.push(0x2F);
    }
    out.extend_from_slice(b);
    out
}

// Returns: glob's _join: the other when either is empty, else os.path.join.
fn gjoin(a: &[u32], b: &[u32]) -> S {
    if a.is_empty() || b.is_empty() {
        return if a.is_empty() { b.to_vec() } else { a.to_vec() };
    }
    join(a, b)
}

// Returns: os.path.split(``p``).
fn split(p: &[u32]) -> (S, S) {
    let i = p.iter().rposition(|&c| c == 0x2F).map(|i| i + 1).unwrap_or(0);
    let (mut head, tail) = (p[..i].to_vec(), p[i..].to_vec());
    if !head.is_empty() && head.iter().any(|&c| c != 0x2F) {
        while head.last() == Some(&0x2F) {
            head.pop();
        }
    }
    (head, tail)
}

// Returns: glob.has_magic(``p``).
fn has_magic(p: &[u32]) -> bool {
    p.iter().any(|&c| c == 0x2A || c == 0x3F || c == 0x5B)
}

// Returns: glob.escape(``p``): each of * ? [ put between brackets.
fn escape(p: &[u32]) -> S {
    let mut out = Vec::with_capacity(p.len());
    for &c in p {
        if c == 0x2A || c == 0x3F || c == 0x5B {
            out.extend([0x5B, c, 0x5D]);
        } else {
            out.push(c);
        }
    }
    out
}

// Returns: Whether ``name`` matches ``pattern`` as fnmatch does, for the two kinds of pattern this
//   glob meets: "*.jsonl", and a name escaped by glob.escape (a literal).
fn fnmatch(name: &[u32], pattern: &[u32]) -> bool {
    if pattern == pystr::s("*.jsonl").as_slice() {
        return name.ends_with(&pystr::s(".jsonl"));
    }
    let mut lit = Vec::with_capacity(pattern.len());
    let mut i = 0;
    while i < pattern.len() {
        if pattern[i] == 0x5B && i + 2 < pattern.len() && pattern[i + 2] == 0x5D {
            lit.push(pattern[i + 1]);
            i += 3;
        } else {
            lit.push(pattern[i]);
            i += 1;
        }
    }
    name == lit.as_slice()
}

// Returns: The names in folder ``dir`` (the current one when empty), only folders when
//   ``dironly``, as glob's _listdir gives them. Errors: what os.scandir raises that is not an
//   OSError (a path that cannot be encoded); an OSError is no names.
fn listdir(dir: &[u32], dironly: bool) -> PyResult<Vec<S>> {
    let path = fspath(if dir.is_empty() { &[0x2E] } else { dir })?;
    let Ok(rd) = std::fs::read_dir(&path) else { return Ok(Vec::new()) };
    let mut out = Vec::new();
    for e in rd.flatten() {
        if dironly && !std::fs::metadata(e.path()).map(|m| m.is_dir()).unwrap_or(false) {
            continue;
        }
        out.push(pystr::decode_surrogateescape(e.file_name().as_bytes()));
    }
    Ok(out)
}

// Returns: glob's _glob1: the names in ``dir`` matching ``pattern`` (hidden ones only for a
//   pattern that starts with a dot).
fn glob1(dir: &[u32], pattern: &[u32], dironly: bool) -> PyResult<Vec<S>> {
    let hidden_ok = pattern.first() == Some(&0x2E);
    Ok(listdir(dir, dironly)?.into_iter()
        .filter(|n| hidden_ok || n.first() != Some(&0x2E))
        .filter(|n| fnmatch(n, pattern)).collect())
}

// Returns: glob's _iglob for ``pattern`` (not recursive), every path it yields.
fn iglob(pattern: &[u32], dironly: bool) -> PyResult<Vec<S>> {
    let (dirname, basename) = split(pattern);
    if !has_magic(pattern) {
        let found = if !basename.is_empty() { lexists(pattern) } else { isdir(&dirname) };
        return Ok(if found { vec![pattern.to_vec()] } else { Vec::new() });
    }
    if dirname.is_empty() {
        return glob1(&[], &basename, dironly);
    }
    let dirs = if dirname.as_slice() != pattern && has_magic(&dirname) {
        iglob(&dirname, true)?
    } else {
        vec![dirname]
    };
    let mut out = Vec::new();
    for d in dirs {
        let names = if has_magic(&basename) {
            glob1(&d, &basename, dironly)?
        } else if !basename.is_empty() {
            if lexists(&gjoin(&d, &basename)) { vec![basename.clone()] } else { Vec::new() }
        } else if isdir(&d) {
            vec![S::new()]
        } else {
            Vec::new()
        };
        for n in names {
            out.push(join(&d, &n));
        }
    }
    Ok(out)
}

// Returns: The transcripts of the session ``event`` came from (the original's transcripts()).
fn transcripts(event: &Value) -> PyResult<Vec<S>> {
    let mut out: Vec<S> = Vec::new();
    let main = json::str_of(json::or(&json::get_s(event, "transcript_path")?,
                                     &Value::Str(S::new())))?;
    if !main.is_empty() {
        out.push(main.clone());
        let suffix = pystr::s(".jsonl");
        let stem = if main.ends_with(&suffix) { &main[..main.len() - suffix.len()] } else { &main };
        let pattern = join(&join(&escape(stem), &pystr::s("subagents")), &pystr::s("*.jsonl"));
        let mut found = iglob(&pattern, false)?;
        found.sort();
        out.extend(found);
    }
    let agent = json::str_of(json::or(&json::get_s(event, "agent_transcript_path")?,
                                      &Value::Str(S::new())))?;
    if !agent.is_empty() && !out.contains(&agent) {
        out.push(agent);
    }
    Ok(out.into_iter().filter(|p| isfile(p)).collect())
}

// Returns: The lines of ``text`` as readlines() gives them in universal newlines mode ("\r\n"
//   and "\r" read as "\n", each line keeping its "\n").
fn lines(text: &[u32]) -> Vec<S> {
    let mut out = Vec::new();
    let mut cur = Vec::new();
    let mut i = 0;
    while i < text.len() {
        let c = text[i];
        if c == 0x0D || c == 0x0A {
            if c == 0x0D && i + 1 < text.len() && text[i + 1] == 0x0A {
                i += 1;
            }
            cur.push(0x0A);
            out.push(std::mem::take(&mut cur));
        } else {
            cur.push(c);
        }
        i += 1;
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

// The tally: each message id's usage (in first-seen order, the last line's value) and the
// models seen.
struct Tally {
    seen: Vec<(S, Value)>,
    index: std::collections::HashMap<S, usize>,
    models: std::collections::BTreeSet<S>,
}

// Adds the assistant messages of the transcript at ``path`` (the original's tally()).
fn tally(path: &[u32], t: &mut Tally) -> PyResult<()> {
    let Ok(bytes) = std::fs::read(fspath(path)?) else { return Ok(()) };
    let text = pystr::decode_replace(&bytes);
    for line in lines(&text) {
        let row = match json::loads(&line) {
            Ok(r) => r,
            Err(e) if e.is_valueerror() => continue,
            Err(e) => return Err(e),
        };
        let msg = if matches!(row, Value::Obj(_)) { json::get_s(&row, "message")? } else {
            Value::Null
        };
        let kind = json::get_s(&row, "type")?;
        let is_assistant = matches!(&kind, Value::Str(k) if *k == pystr::s("assistant"));
        if !is_assistant || !matches!(msg, Value::Obj(_)) {
            continue;
        }
        let id = json::get_s(&msg, "id")?;
        let key_v = if json::truthy(&id) { id } else {
            let r = json::get_s(&row, "requestId")?;
            if json::truthy(&r) { r } else { json::get_s(&row, "uuid")? }
        };
        let key = json::str_of(&key_v)?;
        let usage = json::get_s(&msg, "usage")?;
        let usage = if matches!(usage, Value::Obj(_)) { usage } else { Value::Obj(Vec::new()) };
        match t.index.get(&key) {
            Some(&i) => t.seen[i].1 = usage,
            None => {
                t.index.insert(key.clone(), t.seen.len());
                t.seen.push((key, usage));
            }
        }
        if let Value::Str(m) = json::get_s(&msg, "model")? {
            t.models.insert(m);
        }
    }
    Ok(())
}

// Sends ``request`` to the meter at ``sock`` and reads its answer to the first newline (the
//   original's ask(); what the answer says changes nothing, so it is not parsed).
fn ask(sock_path: &[u32], request: &[u32]) -> PyResult<()> {
    let path = pystr::encode_surrogateescape(sock_path)
        .map_err(|_| PyErr::new("UnicodeEncodeError", ""))?;
    let s = sock::connect(&path, 20.0)?;
    let mut line: Vec<u8> = request.iter().map(|&c| c as u8).collect();
    line.push(b'\n');
    s.sendall(&line)?;
    let mut data = Vec::new();
    while !data.contains(&b'\n') {
        let chunk = s.recv(1 << 16)?;
        if chunk.is_empty() {
            break;
        }
        data.extend_from_slice(&chunk);
    }
    Ok(())
}

// Returns: The original's try block, to its end or the exception that ends it.
fn body(env: &PyEnv, args: &[S]) -> PyResult<()> {
    let meter = args.first().ok_or_else(|| PyErr::new("IndexError", ""))?.clone();
    let input = pyenv::stdin_text(env)?;
    let event = json::loads(if input.is_empty() { &[0x7B, 0x7D] } else { &input })?;
    let sid = json::str_of(json::or(&json::get_s(&event, "session_id")?, &Value::Str(S::new())))?;
    let session: S = sid.into_iter().filter(|&c| pystr::isalnum(c) || c == 0x2D || c == 0x5F)
        .collect();
    let paths = transcripts(&event)?;
    if session.is_empty() || paths.is_empty() {
        return Ok(());
    }
    let mut t = Tally { seen: Vec::new(), index: Default::default(), models: Default::default() };
    for p in &paths {
        tally(p, &mut t)?;
    }
    if t.seen.is_empty() {
        return Ok(());
    }
    let ids = Value::Arr(t.seen.iter().map(|(k, _)| Value::Str(k.clone())).collect());
    let models = Value::Arr(t.models.iter().map(|m| Value::Str(m.clone())).collect());
    let req = Value::Obj(vec![
        (pystr::s("op"), Value::Str(pystr::s("add"))),
        (pystr::s("session"), Value::Str(session)),
        (pystr::s("role"), Value::Str(pystr::s("claude-code"))),
        (pystr::s("ids"), ids),
        (pystr::s("usage"), Value::Obj(t.seen)),
        (pystr::s("models"), models)]);
    let request = json::dumps(&req, true)?;
    ask(&meter, &request)
}

// Returns: 0, after the original's work (see the header).
pub fn run(env: &PyEnv, args: &[S]) -> i32 {
    let _ = body(env, args);
    0
}
