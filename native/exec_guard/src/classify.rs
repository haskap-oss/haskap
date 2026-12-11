// native/exec_guard/src/classify.rs
// Purpose: The exec check's deterministic step, ported from Python: shlex.shlex(line,
//   posix=True, punctuation_chars=";&|") tokenizing, harness.runtime.risk_checker's
//   _segments, _words, _pip_arguments, _local_pip_target, _curl_pipe_shell,
//   _RAW_DOWNLOAD_RUN and _action_host (with urllib.parse.urlsplit's hostname and its
//   checks), classify for a "command" action with no downloads, and execve_guard's plain,
//   shell_script and command_of (shlex.join). Every rule decides exactly as Python 3.12's.
// Used by: guard.rs (the deterministic step of every exec), main.rs (the test mode that
//   tests/entries/test_exec_guard_rust.py compares with Python).

use crate::pystr::{self, basename, eq, is_digit, is_space, is_word, starts, S};
use crate::pytables;
use regex::bytes::Regex;
use std::sync::OnceLock;

// A command longer than this (the RiskChecker's MAX_COMMAND_CHARS) is not parsed here.
pub const MAX_COMMAND_CHARS: usize = 16_000;
// Programs whose arguments name packages to install (execve_guard._INSTALLERS).
const INSTALLERS: [&str; 14] = ["pip", "uv", "python", "pipx", "npm", "npx", "pnpm", "yarn",
                                "cargo", "gem", "go", "conda", "mamba", "poetry"];
// Programs that run a -c script (execve_guard.SHELLS).
pub const SHELLS: [&str; 13] = ["sh", "bash", "dash", "zsh", "ksh", "mksh", "ash", "yash", "posh",
                                "fish", "rbash", "lksh", "pdksh"];
const REGISTRY_HOSTS: [&str; 3] = ["pypi.org", "files.pythonhosted.org", "registry.npmjs.org"];

// ---------------------------------------------------------------------------------------
// shlex

// A shlex state: ' ', 'a', 'c', a quote, the escape, or None (past the end).
#[derive(Clone, Copy, PartialEq)]
enum St {
    Space,
    Word,
    Punct,
    Quote(u32),
    Escape,
    Eof,
}

// Returns: Whether c is one of shlex's wordchars with punctuation_chars set (posix).
fn wordchar(c: u32) -> bool {
    if c < 0x80 {
        let b = c as u8;
        return b.is_ascii_alphanumeric() || b"_~-./*?=".contains(&b);
    }
    (0xDF..=0xF6).contains(&c) || (0xF8..=0xFF).contains(&c) || (0xC0..=0xD6).contains(&c)
        || (0xD8..=0xDE).contains(&c)
}

// Returns: Whether c is shlex's whitespace.
fn ws(c: u32) -> bool {
    c == 0x20 || c == 0x09 || c == 0x0D || c == 0x0A
}

// Returns: Whether c is one of the punctuation characters ";&|".
fn punct(c: u32) -> bool {
    c == 0x3B || c == 0x26 || c == 0x7C
}

// shlex.shlex over one line: its read_token state machine.
struct Lexer<'a> {
    s: &'a [u32],
    pos: usize,
    pushback: Vec<u32>,
    state: St,
    token: S,
}

impl Lexer<'_> {
    // Returns: The next input character ('' at the end is None).
    fn next_char(&mut self) -> Option<u32> {
        if let Some(c) = self.pushback.pop() {
            return Some(c);
        }
        let c = self.s.get(self.pos).copied();
        if c.is_some() {
            self.pos += 1;
        }
        c
    }

    // instream.readline(): skips to just past the next newline (or the end).
    fn readline(&mut self) {
        while self.pos < self.s.len() {
            let c = self.s[self.pos];
            self.pos += 1;
            if c == 0x0A {
                break;
            }
        }
    }

    // Returns: The next token (None at the end). Errors: Err for an unclosed quotation or
    //   a trailing escape (shlex's ValueError).
    fn read_token(&mut self) -> Result<Option<S>, ()> {
        let mut quoted = false;
        let mut escapedstate = St::Word;
        loop {
            let nextchar = self.next_char();
            match self.state {
                St::Eof => {
                    self.token.clear();
                    break;
                }
                St::Space => match nextchar {
                    None => {
                        self.state = St::Eof;
                        break;
                    }
                    Some(c) if ws(c) => {
                        if !self.token.is_empty() || quoted {
                            break;
                        }
                        continue;
                    }
                    Some(0x23) => self.readline(),
                    Some(0x5C) => {
                        escapedstate = St::Word;
                        self.state = St::Escape;
                    }
                    Some(c) if wordchar(c) => {
                        self.token = vec![c];
                        self.state = St::Word;
                    }
                    Some(c) if punct(c) => {
                        self.token = vec![c];
                        self.state = St::Punct;
                    }
                    Some(c) if c == 0x27 || c == 0x22 => self.state = St::Quote(c),
                    Some(c) => {
                        self.token = vec![c];
                        break;
                    }
                },
                St::Quote(q) => {
                    quoted = true;
                    match nextchar {
                        None => return Err(()),
                        Some(c) if c == q => self.state = St::Word,
                        Some(0x5C) if q == 0x22 => {
                            escapedstate = St::Quote(q);
                            self.state = St::Escape;
                        }
                        Some(c) => self.token.push(c),
                    }
                }
                St::Escape => match nextchar {
                    None => return Err(()),
                    Some(c) => {
                        if let St::Quote(q) = escapedstate {
                            if c != 0x5C && c != q {
                                self.token.push(0x5C);
                            }
                        }
                        self.token.push(c);
                        self.state = escapedstate;
                    }
                },
                St::Word | St::Punct => match nextchar {
                    None => {
                        self.state = St::Eof;
                        break;
                    }
                    Some(c) if ws(c) => {
                        self.state = St::Space;
                        if !self.token.is_empty() || quoted {
                            break;
                        }
                        continue;
                    }
                    Some(0x23) => {
                        self.readline();
                        self.state = St::Space;
                        if !self.token.is_empty() || quoted {
                            break;
                        }
                        continue;
                    }
                    Some(c) if self.state == St::Punct => {
                        if punct(c) {
                            self.token.push(c);
                        } else {
                            if !ws(c) {
                                self.pushback.push(c);
                            }
                            self.state = St::Space;
                            break;
                        }
                    }
                    Some(c) if c == 0x27 || c == 0x22 => self.state = St::Quote(c),
                    Some(0x5C) => {
                        escapedstate = St::Word;
                        self.state = St::Escape;
                    }
                    Some(c) if wordchar(c) => self.token.push(c),
                    Some(c) => {
                        self.pushback.push(c);
                        self.state = St::Space;
                        if !self.token.is_empty() || quoted {
                            break;
                        }
                        continue;
                    }
                },
            }
        }
        let result = std::mem::take(&mut self.token);
        if !quoted && result.is_empty() {
            return Ok(None);
        }
        Ok(Some(result))
    }
}

// Returns: list(shlex.shlex(line, posix=True, punctuation_chars=";&|")).
// Errors: Err where shlex raises ValueError.
pub fn shlex_tokens(line: &[u32]) -> Result<Vec<S>, ()> {
    let mut lx = Lexer { s: line, pos: 0, pushback: Vec::new(), state: St::Space, token: S::new() };
    let mut out = Vec::new();
    while let Some(t) = lx.read_token()? {
        out.push(t);
    }
    Ok(out)
}

// Returns: str.splitlines(s).
pub fn splitlines(s: &[u32]) -> Vec<&[u32]> {
    let mut out = Vec::new();
    let (mut i, mut start) = (0usize, 0usize);
    while i < s.len() {
        if pystr::is_line_break(s[i]) {
            let eol = i;
            if s[i] == 0x0D && i + 1 < s.len() && s[i + 1] == 0x0A {
                i += 1;
            }
            out.push(&s[start..eol]);
            start = i + 1;
        }
        i += 1;
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

// ---------------------------------------------------------------------------------------
// risk_checker

// One segment of a command: its words and the separator before it.
pub type Segment = (Vec<S>, S);

// Returns: Whether token t is a control operator of _segments.
fn control(t: &[u32]) -> bool {
    [";", ";;", "&", "&&", "|", "|&", "||"].iter().any(|c| eq(t, c))
}

// Returns: Whether t matches [A-Za-z][A-Za-z0-9+.-]* entirely.
fn scheme_word(t: &[u32]) -> bool {
    match t.first() {
        Some(&c) if c < 0x80 && (c as u8).is_ascii_alphabetic() => {}
        _ => return false,
    }
    t[1..].iter().all(|&c| c < 0x80 && ((c as u8).is_ascii_alphanumeric() || b"+.-".contains(&(c as u8))))
}

// Returns: risk_checker._segments(command).
pub fn segments(command: &[u32]) -> Vec<Segment> {
    let mut out = Vec::new();
    let mut lines = splitlines(command);
    if lines.is_empty() {
        lines.push(command);
    }
    for line in lines {
        let tokens = match shlex_tokens(line) {
            Ok(t) => t,
            Err(()) => continue,
        };
        let mut joined: Vec<S> = Vec::with_capacity(tokens.len());
        let mut i = 0;
        while i < tokens.len() {
            if i + 2 < tokens.len() && scheme_word(&tokens[i]) && eq(&tokens[i + 1], ":")
                && starts(&tokens[i + 2], "/")
            {
                let mut t = tokens[i].clone();
                t.push(0x3A);
                t.extend_from_slice(&tokens[i + 2]);
                joined.push(t);
                i += 3;
            } else {
                joined.push(tokens[i].clone());
                i += 1;
            }
        }
        let mut current: Vec<S> = Vec::new();
        let mut separator = pystr::s(";");
        joined.push(pystr::s(";"));
        for token in joined {
            if !control(&token) {
                current.push(token);
                continue;
            }
            if !current.is_empty() {
                out.push((std::mem::take(&mut current), separator));
            }
            separator = token;
        }
    }
    out
}

// Returns: Whether word w matches ^[A-Za-z_]\w*= (a variable assignment).
fn assignment(w: &[u32]) -> bool {
    match w.first() {
        Some(&c) if c < 0x80 && ((c as u8).is_ascii_alphabetic() || c == 0x5F) => {}
        _ => return false,
    }
    let mut i = 1;
    while i < w.len() && is_word(w[i]) {
        i += 1;
    }
    i < w.len() && w[i] == 0x3D
}

// Returns: pathlib.Path(w).name.
fn path_name(w: &[u32]) -> S {
    w.split(|&c| c == 0x2F)
        .filter(|p| !p.is_empty() && !eq(p, "."))
        .last()
        .map(|p| p.to_vec())
        .unwrap_or_default()
}

// Returns: risk_checker._words(words): the program's name and its arguments, past
//   assignments, env and command.
fn words_of(words: &[S]) -> (S, &[S]) {
    let mut i = 0;
    while i < words.len() && (assignment(&words[i]) || eq(&words[i], "env") || eq(&words[i], "command")) {
        i += 1;
    }
    if i < words.len() {
        (path_name(&words[i]), &words[i + 1..])
    } else {
        (S::new(), &words[words.len()..])
    }
}

// Returns: Whether name matches pip\d+(?:\.\d+)? entirely.
fn pip_version_name(name: &[u32]) -> bool {
    if !starts(name, "pip") {
        return false;
    }
    let r = &name[3..];
    let mut i = 0;
    while i < r.len() && is_digit(r[i]) {
        i += 1;
    }
    if i == 0 {
        return false;
    }
    if i == r.len() {
        return true;
    }
    if r[i] != 0x2E {
        return false;
    }
    let rest = &r[i + 1..];
    !rest.is_empty() && rest.iter().all(|&c| is_digit(c))
}

// Returns: risk_checker._pip_arguments(words): the arguments of a pip install, or None.
fn pip_arguments(words: &[S]) -> Option<&[S]> {
    let (name, rest) = words_of(words);
    let (name, rest): (S, &[S]) = if starts(&name, "python") && rest.len() >= 2 && eq(&rest[0], "-m")
        && eq(&rest[1], "pip")
    {
        (pystr::s("pip"), &rest[2..])
    } else if eq(&name, "uv") && !rest.is_empty() && eq(&rest[0], "pip") {
        (pystr::s("pip"), &rest[1..])
    } else {
        (name, rest)
    };
    if !((eq(&name, "pip") || pip_version_name(&name)) && !rest.is_empty() && eq(&rest[0], "install")) {
        return None;
    }
    Some(&rest[1..])
}

// Returns: word.lower() as far as an ASCII prefix or suffix test can tell (a non-ASCII
//   character whose lower() has no ASCII stays as it is).
fn lower_for_ascii(word: &[u32]) -> S {
    let mut out = S::with_capacity(word.len());
    for &c in word {
        if c < 0x80 {
            out.push((c as u8).to_ascii_lowercase() as u32);
        } else if let Some((_, l)) = pytables::LOWER_ASCII.iter().find(|(k, _)| *k == c) {
            out.extend_from_slice(l);
        } else {
            out.push(c);
        }
    }
    out
}

// Returns: risk_checker._local_pip_target(arguments).
fn local_pip_target(arguments: &[S]) -> bool {
    const TAKES_VALUE: [&str; 24] = ["-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t",
        "--target", "--prefix", "--root", "--src", "--python-version", "--platform",
        "--implementation", "--abi", "--upgrade-strategy", "--proxy", "--cert", "--client-cert",
        "--cache-dir", "--log", "--exists-action", "--config-settings", "-C", "--global-option"];
    const LOCAL: [&str; 4] = ["-r", "--requirement", "--constraint", "-c"];
    let mut i = 0;
    while i < arguments.len() {
        let word = &arguments[i];
        if LOCAL.iter().any(|o| eq(word, o)) {
            if i + 1 < arguments.len() {
                return true;
            }
        } else if TAKES_VALUE.iter().any(|o| eq(word, o)) || eq(word, "--hash") {
            i += 2;
            continue;
        } else if starts(word, "--") || (starts(word, "-") && !eq(word, "-")) {
            i += 1;
            continue;
        } else {
            let lowered = lower_for_ascii(word);
            let drive = word.len() >= 3 && word[0] < 0x80 && (word[0] as u8).is_ascii_alphabetic()
                && word[1] == 0x3A && (word[2] == 0x5C || word[2] == 0x2F);
            if pystr::contains(word, "://")
                || ["git+", "file:", "http:", "https:"].iter().any(|p| starts(&lowered, p))
                || [".", "/", "~"].iter().any(|p| starts(word, p))
                || drive
                || [".whl", ".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz"].iter().any(|e| pystr::ends(&lowered, e))
            {
                return true;
            }
        }
        i += 1;
    }
    false
}

// Returns: risk_checker._curl_pipe_shell(segments).
fn curl_pipe_shell(segments: &[Segment]) -> bool {
    for i in 1..segments.len() {
        let (previous, _) = &segments[i - 1];
        let (current, separator) = &segments[i];
        let (before, _) = words_of(previous);
        let (shell, _) = words_of(current);
        if (eq(separator, "|") || eq(separator, "|&"))
            && (eq(&before, "curl") || eq(&before, "wget"))
            && ["sh", "bash", "dash", "zsh", "ksh", "python", "python3"].iter().any(|s| eq(&shell, s))
        {
            return true;
        }
    }
    false
}

// The command's text with each character as Python's case-insensitive _RAW_DOWNLOAD_RUN
// sees it: a letter (or a character matching one regardless of case) as its lowercase ASCII
// letter, an ASCII digit or punctuation as itself, a newline as itself, other whitespace as
// a space, another word character as "_", anything else as "~".
fn regex_text(command: &[u32]) -> Vec<u8> {
    command
        .iter()
        .map(|&c| {
            if c == 0x0A {
                b'\n'
            } else if is_space(c) {
                b' '
            } else if c < 0x80 {
                (c as u8).to_ascii_lowercase()
            } else if let Some((_, l)) = pytables::ICASE.iter().find(|(k, _)| *k == c) {
                *l as u8
            } else if is_word(c) {
                b'_'
            } else {
                b'~'
            }
        })
        .collect()
}

// Returns: risk_checker._RAW_DOWNLOAD_RUN, compiled for regex_text's ASCII text.
fn raw_download_run() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        let fetch = r"\b(?:curl|wget|fetch)\b";
        let shells = r"(?:sudo[ \n]+)?(?:env[ \n]+(?:[^ \n]+=[^ \n]*[ \n]+)*)?(?:ba|z|da|k|fi)?sh\b|python[0-9.]*\b|perl\b|ruby\b|node\b";
        let pattern = format!("(?-u){fetch}[^|;&\\n]*\\|&?[ \\n]*(?:{shells})|(?:\\$\\(|`|<\\()[ \\n]*{fetch}");
        Regex::new(&pattern).expect("the download pattern compiles")
    })
}

// Returns: Whether _RAW_DOWNLOAD_RUN.search(command) finds a match.
pub fn raw_download(command: &[u32]) -> bool {
    raw_download_run().is_match(&regex_text(command))
}

// Returns: str.strip(s): s without Python whitespace at either end.
fn strip(s: &[u32]) -> &[u32] {
    let a = s.iter().position(|&c| !is_space(c)).unwrap_or(s.len());
    let b = s.iter().rposition(|&c| !is_space(c)).map(|i| i + 1).unwrap_or(a);
    &s[a..b.max(a)]
}

// Returns: (before, found, after) as str.partition(sep) splits s.
fn partition(s: &[u32], sep: u32) -> (&[u32], bool, &[u32]) {
    match s.iter().position(|&c| c == sep) {
        Some(i) => (&s[..i], true, &s[i + 1..]),
        None => (s, false, &[]),
    }
}

// Returns: The text after the last sep (str.rpartition(sep)[2]).
fn after_last(s: &[u32], sep: u32) -> &[u32] {
    match s.iter().rposition(|&c| c == sep) {
        Some(i) => &s[i + 1..],
        None => s,
    }
}

// Returns: Whether c is an ASCII hex digit.
fn hex(c: u32) -> bool {
    c < 0x80 && (c as u8).is_ascii_hexdigit()
}

// Returns: Whether s is an IPv4 address to ipaddress.IPv4Address.
fn ipv4_ok(s: &[u32]) -> bool {
    if s.is_empty() || s.contains(&0x2F) {
        return false;
    }
    let octets: Vec<&[u32]> = s.split(|&c| c == 0x2E).collect();
    if octets.len() != 4 {
        return false;
    }
    octets.iter().all(|o| {
        if o.is_empty() || o.len() > 3 || !o.iter().all(|&c| c < 0x80 && (c as u8).is_ascii_digit()) {
            return false;
        }
        if o.len() > 1 && o[0] == 0x30 {
            return false;
        }
        o.iter().fold(0u32, |v, &c| v * 10 + (c - 0x30)) <= 255
    })
}

// Returns: Whether s is an IPv6 address to ipaddress.IPv6Address (a scope id allowed).
fn ipv6_ok(s: &[u32]) -> bool {
    if s.contains(&0x2F) {
        return false;
    }
    let (addr, sep, scope) = partition(s, 0x25);
    if sep && (scope.is_empty() || scope.contains(&0x25)) {
        return false;
    }
    if addr.is_empty() || addr.len() > 45 {
        return false;
    }
    let mut parts: Vec<S> = Vec::new();
    let mut rest = addr;
    while parts.len() < 9 {
        match rest.iter().position(|&c| c == 0x3A) {
            Some(i) => {
                parts.push(rest[..i].to_vec());
                rest = &rest[i + 1..];
            }
            None => break,
        }
    }
    parts.push(rest.to_vec());
    if parts.len() < 3 {
        return false;
    }
    if parts.last().unwrap().contains(&0x2E) {
        let last = parts.pop().unwrap();
        if !ipv4_ok(&last) {
            return false;
        }
        parts.push(pystr::s("0"));
        parts.push(pystr::s("0"));
    }
    if parts.len() > 9 {
        return false;
    }
    let n = parts.len();
    let mut skip = None;
    for (i, p) in parts.iter().enumerate().take(n - 1).skip(1) {
        if p.is_empty() {
            if skip.is_some() {
                return false;
            }
            skip = Some(i);
        }
    }
    let (hi, lo) = if let Some(k) = skip {
        let mut hi = k;
        let mut lo = n - k - 1;
        if parts[0].is_empty() {
            hi -= 1;
            if hi != 0 {
                return false;
            }
        }
        if parts[n - 1].is_empty() {
            lo -= 1;
            if lo != 0 {
                return false;
            }
        }
        if (8i64 - (hi + lo) as i64) < 1 {
            return false;
        }
        (hi, lo)
    } else {
        if n != 8 || parts[0].is_empty() || parts[n - 1].is_empty() {
            return false;
        }
        (n, 0)
    };
    let hextet = |p: &S| !p.is_empty() && p.len() <= 4 && p.iter().all(|&c| hex(c));
    parts[..hi].iter().all(hextet) && parts[n - lo..].iter().all(hextet)
}

// Returns: Whether urllib.parse._check_bracketed_host(h) passes.
fn bracketed_host_ok(h: &[u32]) -> bool {
    if starts(h, "v") {
        let r = &h[1..];
        let k = r.iter().position(|&c| !hex(c)).unwrap_or(r.len());
        return k > 0 && k < r.len() && r[k] == 0x2E && r.len() > k + 1;
    }
    ipv6_ok(h)
}

// Returns: The host urlsplit(word).hostname gives, as risk_checker._host leaves it (dots
//   stripped from its end), or None (no host, or urlsplit's ValueError).
fn host(word: &[u32]) -> Option<S> {
    let raw = strip(word);
    let start = raw.iter().position(|&c| c > 0x20).unwrap_or(raw.len());
    let url: S = raw[start..].iter().copied().filter(|&c| c != 0x09 && c != 0x0D && c != 0x0A).collect();
    let mut rest: &[u32] = &url;
    if let Some(i) = url.iter().position(|&c| c == 0x3A) {
        if i > 0 && url[0] < 0x80 && (url[0] as u8).is_ascii_alphabetic()
            && url[..i].iter().all(|&c| c < 0x80 && ((c as u8).is_ascii_alphanumeric() || b"+-.".contains(&(c as u8))))
        {
            rest = &url[i + 1..];
        }
    }
    let mut netloc: &[u32] = &[];
    if rest.len() >= 2 && rest[0] == 0x2F && rest[1] == 0x2F {
        let body = &rest[2..];
        let end = body.iter().position(|&c| c == 0x2F || c == 0x3F || c == 0x23).unwrap_or(body.len());
        netloc = &body[..end];
        let (open, close) = (netloc.contains(&0x5B), netloc.contains(&0x5D));
        if open != close {
            return None;
        }
        if open && close {
            let hp = after_last(netloc, 0x40);
            let (before, have, bracketed) = partition(hp, 0x5B);
            let hostname = if have {
                if !before.is_empty() {
                    return None;
                }
                let (h, _, port) = partition(bracketed, 0x5D);
                if !port.is_empty() && port[0] != 0x3A {
                    return None;
                }
                h
            } else {
                partition(hp, 0x3A).0
            };
            if !bracketed_host_ok(hostname) {
                return None;
            }
        }
    }
    if !netloc.is_empty() && !pystr::is_ascii(netloc)
        && netloc.iter().any(|&c| c != 0x40 && c != 0x3A && c != 0x23 && c != 0x3F
                                  && pytables::NFKC_URL_PUNCT.contains(&c))
    {
        return None;
    }
    let hostinfo = after_last(netloc, 0x40);
    let (_, have, bracketed) = partition(hostinfo, 0x5B);
    let hostname = if have { partition(bracketed, 0x5D).0 } else { partition(hostinfo, 0x3A).0 };
    if hostname.is_empty() {
        return None;
    }
    let end = hostname.iter().rposition(|&c| c != 0x2E).map(|i| i + 1).unwrap_or(0);
    if end == 0 {
        return None;
    }
    Some(hostname[..end].to_vec())
}

// Returns: Whether the first host named in the command's words (risk_checker._action_host)
//   is one that is not a package registry; None when no word names a host.
fn unseen_host(segments: &[Segment]) -> Option<bool> {
    for (words, _) in segments {
        for word in words {
            if pystr::contains(word, "://") {
                if let Some(h) = host(word) {
                    let known = pystr::is_ascii(&h) && {
                        let low: S = h.iter().map(|&c| (c as u8).to_ascii_lowercase() as u32).collect();
                        REGISTRY_HOSTS.iter().any(|r| eq(&low, r))
                    };
                    return Some(!known);
                }
            }
        }
    }
    None
}

// Returns: The triggers risk_checker.classify finds in a "command" action with no
//   downloads, no size and no URL of its own, in classify's order.
pub fn classify(command: &[u32]) -> Vec<&'static str> {
    let segs = segments(command);
    classify_segments(command, &segs)
}

// Returns: classify's triggers, given the command's segments.
pub fn classify_segments(command: &[u32], segs: &[Segment]) -> Vec<&'static str> {
    let mut triggers = Vec::new();
    if segs.iter().any(|(w, _)| pip_arguments(w).is_some_and(local_pip_target)) {
        triggers.push("pip_install_local_path_or_url");
    }
    if curl_pipe_shell(segs) || raw_download(command) {
        triggers.push("download_pipe_to_shell");
    }
    let installation = segs.iter().any(|(w, _)| pip_arguments(w).is_some());
    if installation && unseen_host(segs) == Some(true) {
        triggers.push("installation_first_unseen_host");
    }
    if command.len() > MAX_COMMAND_CHARS {
        triggers.push("oversized_action_metadata");
    }
    triggers
}

// ---------------------------------------------------------------------------------------
// execve_guard

// Returns: execve_guard.plain(command, prog_name, shell): whether the deterministic step
//   allows the command without asking the risk service.
pub fn plain(command: &[u32], prog_name: &[u32], shell: bool) -> bool {
    if pystr::contains(command, "://") {
        return false;
    }
    if command.len() > MAX_COMMAND_CHARS {
        return !shell && !INSTALLERS.iter().any(|p| starts(prog_name, p));
    }
    classify(command).is_empty()
}

// Returns: Whether name is one of SHELLS.
fn is_shell(name: &[u32]) -> bool {
    SHELLS.iter().any(|s| eq(name, s))
}

// Returns: execve_guard.shell_script(name, argv): a shell's -c script, or None.
pub fn shell_script(name: &[u32], argv: &[S]) -> Option<S> {
    let mut name: &[u32] = name;
    let mut argv: &[S] = argv;
    if eq(name, "busybox") && !argv.is_empty() {
        if is_shell(basename(&argv[0])) {
            name = basename(&argv[0]);
        } else if argv.len() > 1 && is_shell(&argv[1]) {
            name = &argv[1];
            argv = &argv[1..];
        }
    }
    if !is_shell(name) {
        return None;
    }
    let mut has_c = false;
    let mut i = 1;
    while i < argv.len() {
        let a = &argv[i];
        if eq(a, "--") {
            i += 1;
            break;
        }
        if ["-o", "+o", "-O", "+O", "--rcfile", "--init-file"].iter().any(|o| eq(a, o)) {
            i += 2;
            continue;
        }
        if starts(a, "--") {
            i += 1;
            continue;
        }
        if a.len() > 1 && (a[0] == 0x2D || a[0] == 0x2B) {
            has_c = has_c || (a[0] == 0x2D && a[1..].contains(&0x63));
            i += 1;
            continue;
        }
        break;
    }
    if !has_c {
        return None;
    }
    Some(if i < argv.len() { argv[i].clone() } else { S::new() })
}

// Returns: shlex.quote(s).
fn quote(s: &[u32]) -> S {
    if s.is_empty() {
        return pystr::s("''");
    }
    let safe = s.iter().all(|&c| c < 0x80 && ((c as u8).is_ascii_alphanumeric() || b"@%+=:,./-_".contains(&(c as u8))));
    if safe {
        return s.to_vec();
    }
    let mut out = vec![0x27];
    for &c in s {
        if c == 0x27 {
            out.extend(pystr::s("'\"'\"'"));
        } else {
            out.push(c);
        }
    }
    out.push(0x27);
    out
}

// Returns: execve_guard.command_of(prog_name, argv): a shell's -c script, else the
//   program's name and its arguments, shell-quoted (shlex.join).
pub fn command_of(prog_name: &[u32], argv: &[S]) -> S {
    if let Some(script) = shell_script(prog_name, argv) {
        return script;
    }
    let mut prog_name: &[u32] = prog_name;
    if eq(prog_name, "busybox") && !argv.is_empty() {
        let b = basename(&argv[0]);
        if !b.is_empty() {
            prog_name = b;
        }
    }
    let first: &[u32] = if !prog_name.is_empty() {
        prog_name
    } else if !argv.is_empty() {
        &argv[0]
    } else {
        &[]
    };
    let mut out = quote(first);
    for a in argv.iter().skip(1) {
        out.push(0x20);
        out.extend(quote(a));
    }
    out
}
