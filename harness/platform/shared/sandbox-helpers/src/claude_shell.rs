// harness/platform/shared/sandbox-helpers/src/claude_shell.rs
// Purpose: adapters/claude_code_adapter/shim/claude_shell.py, step for step: what each shell line
//   Claude Code starts in one of its own runs goes through (its commands, and every hook and tool
//   server): the command inside a line of its shell, or a line Haskap did not give, is asked about on
//   the run's risk socket; an allowed one, and a hook's or a server's that Haskap gave, then runs in
//   Haskap's tool shell (tool_shell.rs), in this same process. Linux only. It acts only for a list of
//   what Haskap gave shaped as Haskap writes it (own_runs.trust: lists of texts); for any other, and
//   one it cannot read, it becomes the Python before anything is asked.
// Used by: entry.rs, for `haskap-helper <shim>/claude_shell.py INJAIL TRUSTED LINE` with it, and
//   tool_shell.py, confine.py and unix_client.py in INJAIL, unchanged (own_runs.write_shell, through
//   adapters/_shared/injail/helper_bin.py).

use crate::json::{self, Value};
use crate::pyenv::PyEnv;
use crate::pyerr::PyResult;
use crate::pystr::{self, S};
use crate::{process, risk, tool_shell};

// The status a refused line exits with (a shell's "found but cannot run").
const REFUSED: i32 = 126;

// Returns: Whether ``c`` is the character ``x``.
fn is(c: u32, x: char) -> bool {
    c == x as u32
}

// Returns: Whether ``text`` has the character ``c``.
fn among(c: u32, text: &str) -> bool {
    text.chars().any(|x| is(c, x))
}

// Returns: Where in ``hay`` each ``needle`` starts, first to last.
fn places<'a>(hay: &'a [u32], needle: &'a [u32]) -> impl Iterator<Item = usize> + 'a {
    hay.windows(needle.len()).enumerate().filter(move |(_, w)| *w == needle).map(|(i, _)| i)
}

// Returns: Whether ``line`` ends as Claude Code's shell lines do (the original's FOLDER): the folder it
//   is in afterwards written to one file. (Python's ``$`` also stands before a last line end.)
fn tells_folder(line: &[u32]) -> bool {
    let mark = pystr::s("&& pwd -P >| ");
    let end = line.len() - usize::from(line.last() == Some(&0x0A));
    let mut ends = places(line, &mark).map(|i| i + mark.len());
    ends.any(|from| from < end && !line[from..end].iter().any(|&c| pystr::isspace(c)))
}

// Returns: The command inside a line of Claude Code's shell (the original's inner); None for a line that
//   is not one.
pub fn inner(line: &[u32]) -> Option<S> {
    let mark = pystr::s("&& eval ");
    let at = places(line, &mark).map(|i| i + mark.len())
        .find(|&i| line.get(i).is_some_and(|&c| !pystr::isspace(c)))?;
    if !tells_folder(line) {
        return None;
    }
    let (mut word, mut i, mut quote) = (S::new(), at, None);
    while let Some(&c) = line.get(i) {
        match quote {
            Some('\'') if is(c, '\'') => quote = None,
            Some('\'') => word.push(c),
            Some(_) if is(c, '"') => quote = None,
            Some(_) if is(c, '\\') && line.get(i + 1).is_some_and(|&n| among(n, "\"\\$`")) => {
                i += 1;
                word.push(line[i]);
            }
            Some(_) => word.push(c),
            None if is(c, '\'') => quote = Some('\''),
            None if is(c, '"') => quote = Some('"'),
            None if is(c, '\\') && i + 1 < line.len() => {
                i += 1;
                word.push(line[i]);
            }
            None if pystr::isspace(c) => break,
            None => word.push(c),
        }
        i += 1;
    }
    (quote.is_none() && !word.is_empty()).then_some(word)
}

// Where shlex's reader is: between words, in one, in a run of the shell's own signs, inside a quote, or
// after a backslash (with where it goes on: a word, or the quote it is in).
#[derive(Clone, Copy, PartialEq)]
enum At {
    Space,
    Word,
    Signs,
    Quote(u32),
    Escape(Option<u32>),
    End,
}

// The signs a shell acts on, each run of them a word of its own.
const SIGNS: &str = "();<>|&";

// Returns: The words of ``line`` as shlex.shlex(line, posix=True, punctuation_chars=True) gives them with
//   whitespace_split; None where it raises (a quote or a backslash left open).
fn split(line: &[u32]) -> Option<Vec<S>> {
    let (mut out, mut i, mut at) = (Vec::new(), 0, At::Space);
    // (shlex's read_token, once a word.)
    while at != At::End {
        let (mut token, mut quoted) = (S::new(), false);
        loop {
            let next = line.get(i).copied();
            i += 1;
            match (at, next) {
                (At::Quote(_) | At::Escape(_), None) => return None,
                (_, None) => {
                    at = At::End;
                    break;
                }
                (At::Quote(q), Some(c)) => {
                    quoted = true;
                    if c == q {
                        at = At::Word;
                    } else if is(c, '\\') && is(q, '"') {
                        at = At::Escape(Some(q));
                    } else {
                        token.push(c);
                    }
                }
                (At::Escape(within), Some(c)) => {
                    // (In a quote only the quote and the backslash itself are escaped.)
                    if within.is_some_and(|q| !is(c, '\\') && c != q) {
                        token.push('\\' as u32);
                    }
                    token.push(c);
                    at = within.map_or(At::Word, At::Quote);
                }
                (_, Some(c)) if among(c, " \t\r\n") => {
                    at = At::Space;
                    if !token.is_empty() || quoted {
                        break;
                    }
                }
                (_, Some(c)) if is(c, '#') => {
                    // The rest of the line is a remark.
                    i = line[i..].iter().position(|&x| is(x, '\n')).map_or(line.len(), |n| i + n + 1);
                    at = At::Space;
                    if !token.is_empty() || quoted {
                        break;
                    }
                }
                (At::Signs, Some(c)) if among(c, SIGNS) => token.push(c),
                (At::Signs, Some(_)) => {
                    i -= 1;
                    at = At::Space;
                    break;
                }
                (_, Some(c)) if is(c, '\\') => at = At::Escape(None),
                (_, Some(c)) if is(c, '\'') || is(c, '"') => at = At::Quote(c),
                (At::Space, Some(c)) => {
                    token.push(c);
                    at = if among(c, SIGNS) { At::Signs } else { At::Word };
                }
                (_, Some(c)) if among(c, SIGNS) => {
                    i -= 1;
                    at = At::Space;
                    if !token.is_empty() || quoted {
                        break;
                    }
                }
                (_, Some(c)) => token.push(c),
            }
        }
        if token.is_empty() && !quoted {
            break;
        }
        out.push(token);
    }
    Some(out)
}

// Returns: Whether ``line`` has something outside single quotes that a shell fills in, or a line end.
fn fills_in(line: &[u32]) -> bool {
    let mut i = 0;
    while let Some(&c) = line.get(i) {
        if is(c, '\'') {
            if let Some(n) = line[i + 1..].iter().position(|&x| is(x, '\'')) {
                i += n + 2;
                continue;
            }
        } else if among(c, "$`\n") {
            return true;
        }
        i += 1;
    }
    false
}

// Returns: The words of ``line`` when it is one program and its arguments, with nothing a shell would act
//   on (the original's words); None otherwise.
pub fn words(line: &[u32]) -> Option<Vec<S>> {
    let got = split(line)?;
    let acts = got.iter().any(|w| !w.is_empty() && w.iter().all(|&c| among(c, SIGNS)));
    (!acts && !fills_in(line)).then_some(got)
}

// Returns: The texts of a list of them; None for anything else.
fn texts(v: &Value) -> Option<Vec<S>> {
    let Value::Arr(rows) = v else { return None };
    rows.iter().map(|r| match r {
        Value::Str(s) => Some(s.clone()),
        _ => None,
    }).collect()
}

// Returns: What Haskap gave, in the file at ``path``: (the lines, each its words; the programs); None when
//   it is not shaped as Haskap writes it.
fn given_by_haskap(path: &[u8]) -> Option<(Vec<Vec<S>>, Vec<S>)> {
    let path = <std::ffi::OsStr as std::os::unix::ffi::OsStrExt>::from_bytes(path);
    let doc = json::loads(&pystr::decode_strict(&std::fs::read(path).ok()?)?).ok()?;
    if !matches!(doc, Value::Obj(_)) {
        return None;
    }
    let Value::Arr(rows) = json::get_s(&doc, "lines").ok()? else { return None };
    let lines = rows.iter().map(texts).collect::<Option<_>>()?;
    Some((lines, texts(&json::get_s(&doc, "programs").ok()?)?))
}

// Returns: (whether the safety check allows ``command``, why not), as the original's ask: ``again``, whether
//   it may answer from what it allowed a moment ago. Errors: what the original lets through.
fn ask(env: &PyEnv, command: &[u32], again: bool) -> PyResult<(bool, S)> {
    let place = env.get_s("HASKAP_RISK_SOCKET").unwrap_or_default();
    if place.is_empty() {
        return Ok((false, pystr::s("Haskap's safety check is not reachable from this sandbox.")));
    }
    let answer = risk::exchange_with(&place, risk::TIMEOUT, || {
        json::dumps(&Value::Obj(vec![
            (pystr::s("command"), Value::Str(command.to_vec())),
            (pystr::s("cwd"), Value::Str(process::getcwd()?)),
            (pystr::s("again"), Value::Bool(again))]), true)
    }).and_then(|first| json::loads_bytes(if first.is_empty() { b"{}" } else { &first }));
    let answer = match answer {
        Ok(a) => a,
        Err(e) if e.is_oserror() || e.is_valueerror() => {
            return Ok((false, pystr::s(&format!("Haskap's safety check did not answer ({}).", e.name))));
        }
        Err(e) => return Err(e),
    };
    if !matches!(answer, Value::Obj(_)) {
        return Ok((false, S::new()));
    }
    if matches!(json::get_s(&answer, "allowed")?, Value::Bool(true)) {
        return Ok((true, S::new()));
    }
    let why = json::get_s(&answer, "reason")?;
    Ok((false, json::str_of(json::or(&why, &Value::Str(S::new())))?))
}

// Runs the line ``argv`` gives (``raw``: the arguments' own bytes) in the tool shell when it may. Returns:
//   the exit status when it does not run; one that does never returns.
pub fn run(env: &PyEnv, script: &[u8], raw: &[Vec<u8>], argv: &[S]) -> i32 {
    let given = &argv[2..];
    let line = if given.len() == 1 { given[0].clone() } else { pystr::shlex_join(given) };
    let command = inner(&line);
    if command.is_none() {
        let Some((lines, programs)) = given_by_haskap(&raw[1]) else {
            crate::entry::become_python(script, raw)
        };
        let ours = words(&line).is_some_and(|w| {
            w.first().is_some_and(|first| lines.contains(&w) || programs.contains(first))
        });
        if ours {
            return tool_shell::run(env, given);
        }
    }
    let (ok, why) = ask(env, command.as_ref().unwrap_or(&line), command.is_some())
        .unwrap_or_else(|e| process::die(env, &e));
    if !ok {
        let mut said = pystr::s("Haskap's safety check refused this command: ");
        said.extend(if why.is_empty() { pystr::s("no reason given") } else { why });
        said.push(0x0A);
        env.write_stderr(&said);
        return REFUSED;
    }
    tool_shell::run(env, given)
}
