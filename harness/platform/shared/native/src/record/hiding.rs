// harness/platform/shared/native/src/record/hiding.rs
// Purpose: Takes the secrets Haskap knows out of a text that goes to a model or a teammate, in every way a file or a
//   program writes them, and changes nothing else: what only looks like a secret stays (record/redaction.rs finds
//   that), so a reviewer reads the code as it is and a patch keeps its lines. A part of a value goes too where it can be
//   told from ordinary words: a name or a word in a person's code stays readable beside a key.
// Used by: harness/record/redaction.py (hiding, stands_for_a_value), which names the secrets.

use std::cmp::Reverse;
use std::collections::{BTreeSet, BinaryHeap, HashMap, HashSet};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use base64::Engine;
use base64::alphabet::STANDARD;
use base64::engine::{DecodePaddingMode, GeneralPurpose, GeneralPurposeConfig};
use memchr::memmem::Finder;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::chars;
use crate::data::Any;
use crate::py::Text;
use crate::pyre;
use crate::sre::{DOTALL, Regex, Subject, escape, pattern};
use crate::val::{Val, loaded, quoted};

// What a known value is replaced by (harness.record.redaction.KNOWN).
const KNOWN: &str = "[redacted secret]";
const MIN_KNOWN: usize = 8;
// The least of a value that is known where a line begins or ends (``ends``), and, when it is but the start of an ordinary
// word, how long that must be ("custom" is no piece of a key "customer").
const LEAST_PIECE: usize = 6;
const LEAST_WORD: usize = 12;
// How much of a value is known anywhere in a text: this many characters after the last sign among the first PREFIX of
// them, which a service puts before all its keys (sk-ant-api03-), but no more than MOST of the value (and LEAST_WORD).
const PREFIX: usize = 16;
const AFTER: usize = 8;
const MOST: f64 = 0.6;
// How many characters after what a service puts before all its keys say that a line ends with one.
const SAID: usize = 4;
// How much of a value is read as JSON, how far in, and how many of its fields.
const JSON_CHARS: usize = 65_536;
const JSON_DEPTH: usize = 8;
const JSON_FIELDS: usize = 2000;
// How many marks' surroundings are kept.
const TOLD_MOST: usize = 5000;
// How many characters before and after a mark say where it stands.
const AROUND: usize = 6;
// A text longer than this is read while the server's other work goes on.
const LONG: usize = 4096;

// What a service puts before all its keys (sk-ant-api03-, ghp_).
pattern!(SERVICE, r"(?:[a-z][a-z0-9]{1,7}[-_]){1,3}");
// A plain mail address: many people's differ in their first letters alone, so it is known only as a whole.
pattern!(MAIL, r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+");
// How the place of a file begins, and one that is surely no key which begins with a "/" by chance: in a folder that
// computers have.
pattern!(PLACE, r"(?:~|\.{1,2}|[A-Za-z]:)?[\\/]");
pattern!(
    FOLDERS,
    concat!(
        r"(?:~|\.{1,2}|[A-Za-z]:)?[\\/](?:home|Users|root|etc|var|opt|usr|mnt|media|srv|tmp|run|private|Volumes|Library",
        r"|workspaces?|app|data|secrets|keys|certs|config",
        r"|\.(?:aws|azure|cache|config|docker|gcloud|kube|local|secrets|ssh))[\\/]"
    )
);
pattern!(NO_PLACE, r"[\n?=&;]");
pattern!(PLACE_PARTS, r"[\\/:_.+~ -]+");
// An address without its scheme: a name, its password (the group) and the host.
pattern!(
    SIGNED_IN,
    r"[^\s:/@]+:(\S+)@[\w-]+(?:\.[\w-]+)*(?::\d+)?(?:/\S*)?"
);
// What an address calls a part of it that is a secret (?api_key=, &sig=).
pattern!(
    SECRETS_NAME,
    concat!(
        r"(?i).*(?:key|token|secret|password|passwd|pass|pwd|sig|signature|auth|credentials?|sas|code",
        r"|key[-_]?id)"
    )
);
// A private key as a file holds it, and how the lines of every such key begin: the same words for all of its kind.
pattern!(
    PEM,
    r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----(.*?)(?:-----END|$)",
    DOTALL
);
pattern!(
    KEY_BEGINS,
    r"MI[IGH]|M[CF][0-9A-Za-z+/]CAQ|MHcCAQ|MHQCAQ|b3BlbnNzaC1r"
);
pattern!(KEY_LINE, r"[A-Za-z0-9+/=_-]{8,}");
pattern!(LINE_END, r"\\+[nr]");
// What a name of a password ends with, whatever is before it (PGPASSWORD, db.passwd, Pwd).
pattern!(PASSWORD, r"(?i).*(?:password|passwd|pass|pwd)");
// One setting of a line of them (Server=db;Password=x, host=db password=x).
pattern!(PAIR, r"(?:^|[;\s])([A-Za-z][\w ]{0,40}?) ?= ?([^;\s]+)");
// A sign-in as curl and browsers write it: the name and the password together, in base64.
pattern!(BASIC, r"(?i)(\bbasic\s+)([A-Za-z0-9+/_-]{8,}={0,2})");
pattern!(HOST_ENDS, r"[/?#]");
pattern!(PART_ENDS, r"[/?&#;]");
pattern!(NO_PORT, r":\D");
pattern!(BETWEEN_WORDS, r"[-_.+~ ]+");
pattern!(BETWEEN_NAMES, r"[-_ ]+");

// Which words of one or two letters, or of capitals alone beside others, are words in a name in code.
const WORDS: &str = "
    a ai an as at be by ca cd ci cn db de do e en es eu fr gb go h id if in io ip is it js k kb ki mb md me ml ms my nl no
    of ok on or os p pk pr py qa qr s sk so st t to ts tx tz ui uk up us ux v vm we ws x abc always argv aws btn cfg chk
    cjs cmd cpu css csv ctx cwd dns fmt ftp gcp git gpu hmac html http https iam img jpeg jpg json jwt localhost lts mfa
    mjs mkdir msg mysql nginx npm oidc pdf php pkg png proxy pwd ram rpc sdk sha sms smtp sql src ssh ssl sso stmt svg tcp
    tls tmp tsv tsx txt udp uid uri url usb utc utf uuid vpc vpn www xml yaml yml zip";
static SHORT: LazyLock<HashSet<&str>> = LazyLock::new(|| WORDS.split_whitespace().collect());
// Which letters follow each in a word ("qu", but no other after q): in a row of letters by chance some other pair soon
// stands.
const ROWS: [&str; 26] = [
    "aabcdefghijklmnopqrstuvwxyz",
    "babcdehijlmnoprstuy",
    "cacehiklmnopqrstuvy",
    "dabcdefghijlmnoprstuvwxy",
    "eabcdefghijklmnopqrstuvwxyz",
    "fadefilmnoprstuy",
    "gabeghilmnoprstuwy",
    "habcdefhilmnoprstuwy",
    "iabcdefghiklmnopqrstuvwxz",
    "jaeiosu",
    "kabdefghiklmnoprstuwy",
    "labcdefghiklmnoprstuvwy",
    "mabcdefilmnoprstuwy",
    "nabcdefghijklmnopqrstuvwxyz",
    "oabcdefghijklmnopqrstuvwxyz",
    "pabcdefghiklmnoprstuwy",
    "qu",
    "rabcdefghijklmnopqrstuvwy",
    "sabcdefghiklmnopqrstuvwy",
    "tabcdefghilmnoprstuvwxyz",
    "uabcdefgiklmnoprstvxz",
    "vaceimouy",
    "wabcdefhiklmnoprstu",
    "xacefhioptuvy",
    "yabcdefghilmnoprstuwz",
    "zaeiloyz",
];

// A part of a value that is a secret, and where alone it is known when it is too ordinary to be known by itself: "@" for the
// password of an address, or what it is called; "": everywhere.
type Secret = (Vec<u8>, Vec<u8>);

// ------------------------------------------------------------------ words and values

fn head_of<'a>(text: &'a [u8], mark: &[u8]) -> (&'a [u8], Option<&'a [u8]>) {
    match chars::find(text, mark) {
        Some(at) => (&text[..at], Some(&text[at + mark.len()..])),
        None => (text, None),
    }
}

// Returns: ``urllib.parse.unquote(text)``.
fn unquoted(text: &[u8]) -> Vec<u8> {
    if !text.contains(&b'%') {
        return text.into();
    }
    let mut out = Vec::with_capacity(text.len());
    let mut left = text;
    while !left.is_empty() {
        let plain = left.iter().position(|b| *b >= 128).unwrap_or(left.len());
        let (run, rest) = left.split_at(plain);
        let (mut bytes, mut at) = (Vec::with_capacity(run.len()), 0);
        while at < run.len() {
            let hex = |i: usize| run.get(i).and_then(|b| char::from(*b).to_digit(16));
            match (run[at], hex(at + 1), hex(at + 2)) {
                (b'%', Some(a), Some(b)) => {
                    bytes.push((a * 16 + b) as u8);
                    at += 3;
                }
                (b, ..) => {
                    bytes.push(b);
                    at += 1;
                }
            }
        }
        out.extend(String::from_utf8_lossy(&bytes).bytes());
        let other = rest.iter().position(|b| *b < 128).unwrap_or(rest.len());
        out.extend_from_slice(&rest[..other]);
        left = &rest[other..];
    }
    out
}

// Returns: ``urllib.parse.quote(text)``, "/" left as it is with ``slash``; with small letters in its numbers, with ``small``.
fn in_address(text: &[u8], slash: bool, small: bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len() * 2);
    for b in text {
        match b {
            b'0'..=b'9' | b'A'..=b'Z' | b'a'..=b'z' | b'_' | b'.' | b'-' | b'~' => out.push(*b),
            b'/' if slash => out.push(*b),
            _ if small => out.extend(format!("%{b:02x}").bytes()),
            _ => out.extend(format!("%{b:02X}").bytes()),
        }
    }
    out
}

fn in_json(text: &[u8], ascii: bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len() + 2);
    quoted(&mut out, text, ascii);
    out.pop();
    out.remove(0);
    out
}

// Returns: Value ``v`` in the ways a file or a program writes it: as it is, in a .env, in JSON (also JSON within JSON), in an
//   address, on a web page.
fn written(v: &[u8]) -> BTreeSet<Vec<u8>> {
    let swap = |text: &[u8], all: &[(&str, &str)]| {
        let mut out = text.to_vec();
        for (old, new) in all {
            out = chars::replace(&out, old.as_bytes(), new.as_bytes());
        }
        out
    };
    let page = [
        ("&", "&amp;"),
        ("<", "&lt;"),
        (">", "&gt;"),
        ("\"", "&quot;"),
        ("'", "&#x27;"),
    ];
    let mut out = BTreeSet::from([
        v.to_vec(),
        swap(v, &[("\\", "\\\\"), ("\"", "\\\"")]),
        swap(v, &page),
    ]);
    for ascii in [true, false] {
        let once = in_json(v, ascii);
        out.insert(swap(&once, &[("/", "\\/")]));
        out.insert(in_json(&once, ascii));
        out.insert(once);
    }
    for slash in [true, false] {
        for small in [true, false] {
            out.insert(in_address(v, slash, small));
        }
    }
    out
}

// Returns: The parts of a name in code (getUserById: get, User, By, Id; x509, oauth2callback); None where it has others.
fn parts(w: &[u8]) -> Option<Vec<&[u8]>> {
    let (mut out, mut at) = (Vec::new(), 0);
    let run = |from: usize, is: fn(&u8) -> bool| w[from..].iter().take_while(|b| is(b)).count();
    while at < w.len() {
        let large = run(at, u8::is_ascii_uppercase);
        let small = run(at + large, u8::is_ascii_lowercase);
        // (Of several capitals before small letters the last is the next word's.)
        let n = match (large, small) {
            (0, 0) => run(at, u8::is_ascii_digit),
            (0 | 1, n) => large + n,
            (_, 0) => large,
            _ => large - 1,
        };
        if n == 0 {
            return None;
        }
        out.push(&w[at..at + n]);
        at += n;
    }
    Some(out)
}

fn all_chars(w: &[u8], is: fn(char) -> bool) -> bool {
    !w.is_empty() && chars::each(w).all(|(_, c)| char::from_u32(c).is_some_and(is))
}

// Returns: Whether ``w``, letters and digits alone, reads as a name in code: words, each begun with a capital or the first of
//   them, with a few numbers. (Of a key that came by chance hardly one does: its capitals stand anywhere.)
fn is_word(w: &[u8]) -> bool {
    if !w.is_ascii() {
        return all_chars(w, pyre::is_alpha);
    }
    let Some(parts) = parts(w) else { return false };
    if w.iter().all(u8::is_ascii_digit) {
        return w.len() <= 8;
    }
    let (numbers, words): (Vec<_>, Vec<_>) = parts.into_iter().partition(|x| x[0].is_ascii_digit());
    // (Ten signs or more of a to f and numbers are no word but a number.)
    let hex = w.len() >= 10 && w.iter().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
    if numbers.len() > 2 || numbers.iter().any(|x| x.len() > 4) || (!numbers.is_empty() && hex) {
        return false;
    }
    words.iter().all(|x| {
        let small = String::from_utf8_lossy(x).to_ascii_lowercase();
        let pair = |p: &[u8]| ROWS[usize::from(p[0] - b'a')].as_bytes()[1..].contains(&p[1]);
        // (Capitals alone are a word by themselves: STAGING, TENANT2.)
        SHORT.contains(small.as_str())
            || ((3..=20).contains(&x.len())
                && !(words.len() > 1 && x.iter().all(u8::is_ascii_uppercase))
                && small.as_bytes().windows(2).all(pair))
    })
}

// Returns: Whether part ``s`` of an address is more than words, or words and numbers, joined as a name is (my-project,
//   app_2024, getUserById): letters and digits mixed, or letters no word has.
fn is_odd(s: &[u8]) -> bool {
    if chars::len(s) < MIN_KNOWN {
        return false;
    }
    let plain = unquoted(s);
    let all = BETWEEN_WORDS.split(&plain, 0);
    let odd: Vec<_> = all
        .into_iter()
        .filter(|w| !w.is_empty() && !is_word(w))
        .collect();
    odd.len() > 1 || odd.iter().any(|w| chars::len(w) >= LEAST_PIECE)
}

// Returns: Whether ``piece`` is ordinary words alone: letters, all small, all large, or the first of each word large.
fn is_plain(piece: &[u8]) -> bool {
    chars::words(piece).all(|w| {
        if !all_chars(w, pyre::is_alpha) {
            return false;
        }
        let (mut small, mut large, mut both) = (false, false, false);
        // (Whether each word in it begins with a large letter and goes on with small ones: str.istitle.)
        let (mut title, mut before) = (true, false);
        for c in chars::each(w).filter_map(|(_, c)| char::from_u32(c)) {
            // (A letter that is two, "ǅ", is neither small nor large, but begins a word.)
            let is_small = c.is_lowercase();
            let is_large = c.is_uppercase();
            let is_both = !is_small && !is_large && c.to_lowercase().next() != Some(c);
            small |= is_small;
            large |= is_large;
            both |= is_both;
            title &= if is_small {
                before
            } else {
                !((is_large || is_both) && before)
            };
            before = is_small || is_large || is_both;
        }
        (small || large || both) && (title || (!both && small != large))
    })
}

// Returns: ``value``, which an address or a list of settings calls ``name``, a secret's; None for one of a few characters.
//   (Letters alone may be a secret there: a long one is known by itself, but a name only behind its own.)
fn said_secret(name: &[u8], value: &[u8]) -> Option<Secret> {
    if is_odd(value) {
        return Some((value.into(), Vec::new()));
    }
    (chars::len(value) >= SAID).then(|| (value.into(), name.into()))
}

// Returns: The lines of the private key in ``v`` (its line ends as they are, written \n, or lost when it was pasted as one
//   line: a file has 64 characters in each, OpenSSH's 70); nothing for what holds none.
fn key_lines(v: &[u8]) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    if !chars::has(v, "PRIVATE KEY") {
        return out;
    }
    let of = Subject::new(v);
    for body in PEM.all(&of).filter_map(|m| m.text(1, &of)) {
        let body = LINE_END.put(body, "\n");
        let body = Subject::new(&body);
        for line in KEY_LINE.all(&body).filter_map(|m| m.text(0, &body)) {
            if line.len() <= 80 {
                out.push(line.to_vec());
            } else {
                out.extend([64, 70].iter().flat_map(|n| line.chunks(*n)).map(Vec::from));
            }
        }
    }
    out.retain(|line| line.len() >= MIN_KNOWN);
    out
}

// Returns: Whether ``v`` is the place of a file on a computer (/home/maria/keys/account.json), not a key with a "/" in it: it
//   is in a folder that computers have, or made of words alone.
fn is_place(v: &[u8]) -> bool {
    let of = Subject::new(v);
    let ends = v.iter().filter(|b| matches!(b, b'/' | b'\\')).count();
    if PLACE.at_start(&of).is_none() || ends < 2 || NO_PLACE.is_in(v) {
        return false;
    }
    let parts = PLACE_PARTS.split(v, 0);
    FOLDERS.at_start(&of).is_some() || parts.iter().all(|w| w.is_empty() || is_word(w))
}

// Returns: What secrets_of says of JSON object ``v`` (a cloud's key file); nothing for what is none, or names no secret.
fn of_json(v: &[u8]) -> Vec<Secret> {
    let mut out = Vec::new();
    if !chars::lstrip(v, chars::is_space).starts_with(b"{") || chars::len(v) > JSON_CHARS {
        return out;
    }
    let Ok(Some(whole)) = loaded(v) else {
        return out;
    };
    let (mut todo, mut seen): (Vec<(&Val, Text, usize)>, usize) =
        (vec![(&whole, Text::default(), 0)], 0);
    while seen < JSON_FIELDS
        && let Some((it, name, deep)) = todo.pop()
    {
        seen += 1;
        match it {
            Val::Dict(d) if deep < JSON_DEPTH => {
                todo.extend(d.iter().map(|(k, x)| (x, k.clone(), deep + 1)));
            }
            Val::List(l) if deep < JSON_DEPTH => {
                todo.extend(l.iter().map(|x| (x, name.clone(), deep + 1)));
            }
            Val::Str(it) => {
                let it: &[u8] = it.as_ref();
                let lines = key_lines(it);
                if !lines.is_empty() {
                    out.extend(lines.into_iter().map(|line| (line, Vec::new())));
                } else if SECRETS_NAME.is_all(name.as_ref()) {
                    out.extend(said_secret(name.as_ref(), it));
                } else if chars::has(it, "://") {
                    // (An address stays, but not the password in it.)
                    out.extend(secrets_of(it).into_iter().filter(|s| s.1 == b"@"));
                }
            }
            _ => {}
        }
    }
    out
}

// Returns: The parts of value ``v`` that are the secret, each with where alone it is known: all of ``v``, but of an address its
//   password, its name to sign in with and what it calls a key or a token; of one that has none, each part of its path
//   that is made of no words, as is a long one of any. Nothing for one that is known only as a whole (a mail address, an
//   address without any, the place of a key file: what it begins with is the folder of much else). Of a line of settings (AccountName=a;AccountKey=x) it is what is called a key or a password
//   there. Of a JSON object it is the same, by the names of its fields; of a private key, each line of it.
fn secrets_of(v: &[u8]) -> Vec<Secret> {
    let of = Subject::new(v);
    if MAIL.whole(&of).is_some() || is_place(v) {
        return Vec::new();
    }
    let mut within = of_json(v);
    if within.is_empty() {
        within.extend(key_lines(v).into_iter().map(|line| (line, Vec::new())));
    }
    if !within.is_empty() {
        return within;
    }
    if PAIR.at_start(&of).is_some() {
        let pairs: Vec<_> = PAIR
            .all(&of)
            .filter_map(|m| Some((m.text(1, &of)?, m.text(2, &of)?)))
            .collect();
        let quote = || chars::one_of("'\"");
        let secret = |(name, value): &(&[u8], &[u8])| {
            let value = chars::rstrip(chars::lstrip(value, quote()), quote());
            SECRETS_NAME
                .is_all(name)
                .then(|| said_secret(name, value))
                .flatten()
        };
        let named: Vec<_> = pairs.iter().filter_map(secret).collect();
        if pairs.len() > 1 && !named.is_empty() {
            return named;
        }
    }
    let (_, Some(mut rest)) = head_of(v, b"://") else {
        // (An address without its scheme: name:password@host. Any other "@" is one of the value's own signs.)
        let plain = SIGNED_IN
            .whole(&of)
            .and_then(|m| m.text(1, &of).map(Vec::from));
        return vec![plain.map_or_else(
            || (v.into(), Vec::new()),
            |password| (password, b"@".into()),
        )];
    };
    let host = HOST_ENDS.split(rest, 1)[0];
    // (A password with a "/" in it as it is ends the host too early.)
    let signed = if !host.contains(&b'@') && NO_PORT.is_in(host) {
        rest
    } else {
        host
    };
    let mut out: Vec<Secret> = Vec::new();
    if let Some(at) = signed.iter().rposition(|b| *b == b'@') {
        let (name, password) = head_of(&signed[..at], b":");
        let password = password.unwrap_or_default();
        rest = &rest[at + 1..];
        if !password.is_empty() {
            out.push((password.into(), b"@".into()));
        }
        if is_odd(name) && (password.is_empty() || chars::len(name) >= PREFIX) {
            out.push((name.into(), Vec::new()));
        }
    }
    let mut places = Vec::new();
    for part in &PART_ENDS.split(rest, 0)[1..] {
        match head_of(part, b"=") {
            (name, Some(value)) if SECRETS_NAME.is_all(name) => {
                out.extend(said_secret(name, value))
            }
            (_, value) => places.push(value.unwrap_or(part)),
        }
    }
    let alone = out.is_empty();
    let long = |p: &&&[u8]| is_odd(p) && (alone || chars::len(p) >= PREFIX);
    out.extend(places.iter().filter(long).map(|p| (p.to_vec(), Vec::new())));
    out
}

// Returns: The places in a text where secret ``p``, too ordinary to be known by itself, is known: what is before it is the first
//   group. ``behind``: "@" for the password of an address, which stands between ":" and "@", or what it is called: that
//   name before a "=" or ":", with any capitals, and any name of a password for a password.
// Errors: Why one of them cannot be looked for, without a word of the secret: it would stay in every text.
fn places(p: &[u8], behind: &[u8]) -> Result<Vec<Regex>, String> {
    let mut ways: Vec<_> = written(p).into_iter().collect();
    ways.sort_by_key(|w| std::cmp::Reverse(chars::len(w)));
    // (A half of a pair stands in no pattern: a secret with one is known in its value alone.)
    let ways: Vec<_> = ways
        .iter()
        .filter_map(|w| std::str::from_utf8(w).ok())
        .map(escape)
        .collect();
    if ways.is_empty() {
        return Ok(Vec::new());
    }
    let it = format!("(?:{})", ways.join("|"));
    let name = if behind == b"@" || PASSWORD.is_all(behind) {
        "(?:password|passwd|pass|pwd)".to_owned()
    } else {
        let all = BETWEEN_NAMES.split(behind, 0);
        let all: Vec<_> = all
            .into_iter()
            .map(|w| escape(&String::from_utf8_lossy(w)))
            .collect();
        format!("(?<![A-Za-z0-9]){}", all.join("[-_ ]?"))
    };
    let mut out = Vec::new();
    if behind == b"@" {
        out.push(format!("(:){it}(?=@)"));
    }
    out.push(format!(
        r#"((?i:{name})[\\"']*[ \t]*[=:][ \t]*[\\"']*){it}(?!\w)"#
    ));
    let all = out.iter().map(|p| Regex::new(p, 0));
    all.collect::<Result<_, _>>().map_err(|_| {
        format!(
            "a known secret of {} characters cannot be looked for",
            chars::len(p)
        )
    })
}

// Returns: How many of the first characters of ``v`` say that it is this value and no other of its kind.
fn head(v: &[u8]) -> usize {
    let long = chars::len(v);
    if KEY_BEGINS.begins(v) {
        return long;
    }
    let signs = chars::each(v).take(PREFIX).enumerate();
    let signs = signs.filter(|(_, (_, c))| !chars::is_alnum(*c));
    let sign = signs.map(|(i, _)| i + 1).last().unwrap_or(0);
    let most = (long as f64 * MOST).round_ties_even() as usize;
    let n = (sign + AFTER).min(most.max(LEAST_WORD)).min(long);
    if n == long || !is_plain(chars::cut(v, n)) {
        return n;
    }
    // (Once it is no ordinary words any more, no further character makes it so again.)
    let (mut low, mut high) = (n, long);
    while low < high {
        let middle = (low + high) / 2;
        if is_plain(chars::cut(v, middle)) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    low
}

// Returns: Whether ``piece`` of a value may be told from an ordinary word, and (``first``: a start of it) from the start of every
//   key of its service.
fn is_telling(piece: &[u8], first: bool) -> bool {
    let long = chars::len(piece);
    if first && long < 48 && KEY_BEGINS.begins(piece) {
        return false;
    }
    let before = first
        .then(|| SERVICE.at_start(&Subject::new(piece)))
        .flatten();
    long >= before.map_or(LEAST_PIECE, |m| m.end() + SAID)
        && (chars::len(chars::strip(piece)) >= LEAST_WORD || !is_plain(piece))
}

// ------------------------------------------------------------------ taking them out

// A value of which a part is known too: its bytes, and how many of them at its start and at its end are enough.
struct Value {
    all: Vec<u8>,
    // How many characters it has.
    long: usize,
    first: Finder<'static>,
    last: Finder<'static>,
}

impl Value {
    fn new(all: Vec<u8>) -> Self {
        let first = chars::cut(&all, head(&all));
        let mut back = Vec::with_capacity(all.len());
        let signs: Vec<u32> = chars::each(&all).map(|(_, c)| c).collect();
        signs.iter().rev().for_each(|c| chars::push(&mut back, *c));
        let last = chars::end(&all, head(&back));
        Value {
            first: Finder::new(first).into_owned(),
            last: Finder::new(last).into_owned(),
            long: signs.len(),
            all,
        }
    }

    // Returns: ``text`` without each start of it that is long enough, and each end; None when it has none.
    fn out_of(&self, text: &[u8]) -> Option<Vec<u8>> {
        let (first, last) = (self.first.needle().len(), self.last.needle().len());
        if self.first.find(text).is_none() && self.last.find(text).is_none() {
            return None;
        }
        let (mut out, mut at) = (Vec::with_capacity(text.len()), 0);
        while let Some(i) = self.first.find(&text[at..]).map(|i| at + i) {
            let more = text[i + first..].iter().zip(&self.all[first..]);
            let mut n = first + more.take_while(|(a, b)| a == b).count();
            while n < self.all.len() && self.all[n] & 0xc0 == 0x80 {
                n -= 1;
            }
            out.extend_from_slice(&text[at..i]);
            out.extend(KNOWN.bytes());
            at = i + n;
        }
        out.extend_from_slice(&text[at..]);
        let text = std::mem::take(&mut out);
        at = 0;
        while let Some(i) = self.last.find(&text[at..]).map(|i| at + i) {
            let before = self.all.len() - last;
            let more = text[at..i]
                .iter()
                .rev()
                .zip(self.all[..before].iter().rev());
            let mut n = more.take_while(|(a, b)| a == b).count();
            while n > 0 && text[i - n] & 0xc0 == 0x80 {
                n -= 1;
            }
            out.extend_from_slice(&text[at..i - n]);
            out.extend(KNOWN.bytes());
            at = i + last;
        }
        out.extend_from_slice(&text[at..]);
        Some(out)
    }
}

// Returns: ``text`` with KNOWN in the place of each of ``all`` in it, from its start on; where several begin at one place, of
//   the first of them. (Each is looked for by itself: made into one pattern, a long value takes a time that grows with its
//   square.)
fn without(text: &[u8], all: &[&Finder<'static>]) -> Vec<u8> {
    let next = |w: &Finder<'_>, at: usize| w.find(&text[at..]).map(|i| at + i);
    // (Where each is next, the nearest at the top; of those that are as near, the first of ``all``.)
    let first = all.iter().enumerate();
    let mut places: BinaryHeap<_> = first
        .filter_map(|(n, w)| Some(Reverse((next(w, 0)?, n))))
        .collect();
    let (mut out, mut at) = (Vec::with_capacity(text.len()), 0);
    while let Some(Reverse((i, n))) = places.pop() {
        if i >= at {
            out.extend_from_slice(&text[at..i]);
            out.extend(KNOWN.bytes());
            at = i + all[n].needle().len();
        }
        places.extend(next(all[n], at).map(|i| Reverse((i, n))));
    }
    out.extend_from_slice(&text[at..]);
    out
}

// What stood around each mark that was put in the place of a value, in this process: a text may also hold the same words
// because it is about them.
// (Each what was before it, a line end, and what was after it. Whoever reads them takes them as they are now: the lock is
// held for no work on a text, which may be long.)
static TOLD: LazyLock<Mutex<Arc<HashSet<Vec<u8>>>>> = LazyLock::new(Mutex::default);

// Returns: The few characters (AROUND) before and after each mark in ``text``, on its line.
fn around(text: &[u8]) -> HashSet<(&[u8], &[u8])> {
    let marks = memchr::memmem::find_iter(text, KNOWN);
    let on_line = |at: usize| {
        let before = chars::end(&text[..at], AROUND);
        let after = chars::cut(&text[at + KNOWN.len()..], AROUND);
        let line = before
            .iter()
            .rposition(|b| *b == b'\n')
            .map_or(0, |i| i + 1);
        (&before[line..], head_of(after, b"\n").0)
    };
    marks.map(on_line).collect()
}

// Returns: Whether what stood around a mark, ``before`` and ``after``, is in ``told``, or holds what is: the end of the one
//   and the start of the other, of more than 3 characters together. (Looked for by each of the few such it can be, however
//   many are told.)
fn is_told(told: &HashSet<Vec<u8>>, before: &[u8], after: &[u8]) -> bool {
    let starts = |of: &[u8]| -> Vec<usize> {
        let all = chars::each(of).map(|(i, _)| i);
        all.chain([of.len()]).collect()
    };
    let (ends, starts) = (starts(before), starts(after));
    let mut key = Vec::with_capacity(before.len() + after.len() + 1);
    for (n, from) in ends.iter().rev().enumerate() {
        for (m, to) in starts.iter().enumerate() {
            let is_all = *from == 0 && *to == after.len();
            if n + m <= 3 && !is_all {
                continue;
            }
            key.clear();
            key.extend_from_slice(&before[*from..]);
            key.push(b'\n');
            key.extend_from_slice(&after[..*to]);
            if told.contains(&key) {
                return true;
            }
        }
    }
    false
}

type Grams = HashMap<Vec<u8>, Vec<usize>>;

// What takes the values ``known_secrets`` named out of a text (harness.record.redaction.hiding).
#[pyclass(module = "harness.record.redaction", frozen)]
struct Hider {
    // The values and their parts that are known by themselves.
    values: Vec<Vec<u8>>,
    pieces: Vec<Value>,
    // Each in every way it is written, the longest first.
    known: Vec<Finder<'static>>,
    // The ones too ordinary for that, and where alone each is known: the ways it is written, and what finds it there.
    ordinary: Vec<Vec<u8>>,
    placed: Vec<(Vec<Finder<'static>>, Vec<Regex>)>,
    // Every few characters of a piece, and the pieces that have them: what a line can begin or end with to be looked at for
    // one of these.
    grams: Option<Grams>,
}

impl Hider {
    // Errors: as places() has them.
    fn of(values: Vec<Vec<u8>>, ends: bool) -> Result<Self, String> {
        let (mut pieces, mut weak): (Vec<Vec<u8>>, BTreeSet<Secret>) = Default::default();
        for (piece, behind) in values.iter().flat_map(|v| secrets_of(v)) {
            let plain = unquoted(&piece);
            let ways = if plain == piece {
                vec![piece]
            } else {
                vec![piece, plain]
            };
            for p in ways {
                let alone = behind.is_empty()
                    || (behind == b"@" && chars::len(&p) >= MIN_KNOWN && !is_plain(&p));
                if alone {
                    if !pieces.contains(&p) {
                        pieces.push(p);
                    }
                } else if !p.is_empty() {
                    weak.insert((p, behind.clone()));
                }
            }
        }
        let all: BTreeSet<_> = values
            .iter()
            .chain(&pieces)
            .flat_map(|v| written(v))
            .collect();
        let mut known: Vec<_> = all.into_iter().collect();
        known.sort_by_key(|w| std::cmp::Reverse(chars::len(w)));
        let grams = ends.then(|| {
            let mut grams = Grams::new();
            for (n, v) in pieces.iter().enumerate() {
                let mut at: Vec<usize> = chars::each(v).map(|(i, _)| i).collect();
                at.push(v.len());
                for (a, b) in at.iter().zip(at.iter().skip(LEAST_PIECE)) {
                    let has = grams.entry(v[*a..*b].to_vec()).or_default();
                    if has.last() != Some(&n) {
                        has.push(n);
                    }
                }
            }
            grams
        });
        let finder = |w: Vec<u8>| Finder::new(&w).into_owned();
        let placed = weak.iter().map(|(p, behind)| {
            let ways = written(p).into_iter().map(finder).collect();
            Ok((ways, places(p, behind)?))
        });
        Ok(Hider {
            placed: placed.collect::<Result<_, String>>()?,
            ordinary: weak.into_iter().map(|(p, _)| p).collect(),
            pieces: pieces.into_iter().map(Value::new).collect(),
            known: known.into_iter().map(finder).collect(),
            values,
            grams,
        })
    }

    // Returns: Whether base64 ``word`` holds a name and a password of which one is known.
    fn signs_in(&self, word: &[u8]) -> bool {
        const LOOSE: GeneralPurpose = GeneralPurpose::new(
            &STANDARD,
            GeneralPurposeConfig::new()
                .with_decode_allow_trailing_bits(true)
                .with_decode_padding_mode(DecodePaddingMode::Indifferent),
        );
        let word: Vec<u8> = word
            .iter()
            .filter(|b| **b != b'=')
            .map(|b| match b {
                b'-' => b'+',
                b'_' => b'/',
                b => *b,
            })
            .collect();
        let Ok(said) = LOOSE.decode(word) else {
            return false;
        };
        let said = String::from_utf8_lossy(&said);
        // (A password too ordinary to be known by itself is one after a name, as in its address.)
        let password = said.split_once(':').map_or("", |(_, p)| p).as_bytes();
        let mut all = self.values.iter().chain(self.pieces.iter().map(|p| &p.all));
        all.any(|v| chars::has(said.as_bytes(), v)) || self.ordinary.iter().any(|p| p == password)
    }

    // Returns: ``line`` without the end of a value that it begins with, or the start of one that it ends with.
    fn cut_ends(&self, line: &[u8], grams: &Grams) -> Option<Vec<u8>> {
        // (What a program puts after words it cut, and the end of its line.)
        let bare = |line: &[u8]| {
            let gone = |c| matches!(c, 0x20 | 0x2e | 0x2026 | 0x0d);
            chars::rstrip(line, gone).len()
        };
        // The first piece from the ``n``th on that has what ``line`` begins or ends with.
        let next = |line: &[u8], n: usize| {
            let (start, end) = (chars::cut(line, LEAST_PIECE), chars::end(line, LEAST_PIECE));
            let has = [start, end].into_iter().filter_map(|of| grams.get(of));
            has.filter_map(|has| has.get(has.partition_point(|p| *p < n)))
                .min()
                .copied()
        };
        let mut body = bare(line);
        let mut n = next(&line[..body], 0)?;
        let (mut out, mut changed) = (line.to_vec(), false);
        loop {
            let Value { all: v, long, .. } = &self.pieces[n];
            let start = Finder::new(chars::cut(&out[..body], LEAST_PIECE)).into_owned();
            // (No longer piece than the line is.)
            let here = chars::len(chars::cut(&out[..body], *long));
            let least = (long - here).max(1);
            let mut from = chars::at(v, least);
            while let Some(at) = v.get(from..).and_then(|v| start.find(v)) {
                let at = from + at;
                if out[..body].starts_with(&v[at..]) && is_telling(&v[at..], false) {
                    out.splice(..v.len() - at, KNOWN.bytes());
                    changed = true;
                    break;
                }
                from = at + 1;
            }
            body = bare(&out);
            // (As long as that still: what it began with went for a mark.)
            let end = Finder::new(chars::end(&out[..body], LEAST_PIECE)).into_owned();
            let mut from = 0;
            while let Some(at) = v.get(from..).and_then(|v| end.find(v)) {
                let to = from + at + end.needle().len();
                if to > body {
                    break;
                }
                if out[..body].ends_with(&v[..to]) && is_telling(&v[..to], true) {
                    out.splice(body - to..body, KNOWN.bytes());
                    changed = true;
                    break;
                }
                from += at + 1;
            }
            body = bare(&out);
            match next(&out[..body], n + 1) {
                Some(more) => n = more,
                None => return changed.then_some(out),
            }
        }
    }

    // Returns: ``text`` without them, None when it has none.
    fn hide(&self, text: &[u8]) -> Option<Vec<u8>> {
        let mut now: Option<Vec<u8>> = None;
        // (Looking for each is quicker than looking for any of them, by far in a long text.)
        let there: Vec<_> = self
            .known
            .iter()
            .filter(|w| w.find(text).is_some())
            .collect();
        if !there.is_empty() {
            now = Some(without(text, &there));
        }
        let here = now.as_deref().unwrap_or(text);
        if here.windows(5).any(|w| w.eq_ignore_ascii_case(b"basic")) || !here.is_ascii() {
            let of = Subject::new(here);
            let (out, _) = BASIC.sub(&of, |m| {
                let (before, word) = (m.text(1, &of)?, m.text(2, &of)?);
                self.signs_in(word)
                    .then(|| [before, KNOWN.as_bytes()].concat())
            });
            now = out.or(now);
        }
        for (ways, places) in &self.placed {
            for place in places {
                let here = now.as_deref().unwrap_or(text);
                if !ways.iter().any(|w| w.find(here).is_some()) {
                    continue;
                }
                let of = Subject::new(here);
                let (out, _) =
                    place.sub(&of, |m| Some([m.text(1, &of)?, KNOWN.as_bytes()].concat()));
                now = out.or(now);
            }
        }
        for v in &self.pieces {
            now = v.out_of(now.as_deref().unwrap_or(text)).or(now);
        }
        if let Some(grams) = &self.grams {
            let here = now.as_deref().unwrap_or(text);
            let (mut out, mut changed) = (Vec::with_capacity(here.len()), false);
            for (n, line) in chars::split(here, b'\n').enumerate() {
                if n > 0 {
                    out.push(b'\n');
                }
                match self.cut_ends(line, grams) {
                    Some(cut) => {
                        out.extend(cut);
                        changed = true;
                    }
                    None => out.extend_from_slice(line),
                }
            }
            if changed {
                now = Some(out);
            }
        }
        let now = now.filter(|now| now != text)?;
        let there = around(&now).into_iter();
        let there: Vec<_> = there.map(|(a, b)| [a, b"\n", b].concat()).collect();
        let mut told = TOLD.lock().unwrap_or_else(PoisonError::into_inner);
        if told.len() > TOLD_MOST {
            *told = Arc::default();
        }
        Arc::make_mut(&mut told).extend(there);
        Some(now)
    }
}

#[pymethods]
impl Hider {
    // Errors: ValueError for a secret that cannot be looked for: no text goes out with one in it unseen.
    #[new]
    fn new(py: Python<'_>, values: Vec<Text>, ends: bool) -> PyResult<Self> {
        let values = values.iter().map(|v| v.as_ref().to_vec()).collect();
        py.detach(|| Hider::of(values, ends))
            .map_err(PyValueError::new_err)
    }

    fn __call__<'py>(&self, text: &Any<'py>) -> PyResult<Any<'py>> {
        let py = text.py();
        if self.values.is_empty() || !text.is_truthy()? {
            return Ok(text.clone());
        }
        let was: Text = text.extract()?;
        let was: &[u8] = was.as_ref();
        let now = if was.len() > LONG {
            py.detach(|| self.hide(was))
        } else {
            self.hide(was)
        };
        match now {
            None => Ok(text.clone()),
            Some(now) => Ok(Text::part(&now).into_pyobject(py)?.into_any()),
        }
    }
}

// Returns: Whether a mark in ``text`` stands in the place of a value, as far as this process put it there.
#[pyfunction]
fn stands_for_a_value(py: Python<'_>, text: Text) -> bool {
    let text: &[u8] = text.as_ref();
    let stands = || {
        let all = around(text);
        if all.is_empty() {
            return false;
        }
        let told = { TOLD.lock().unwrap_or_else(PoisonError::into_inner) }.clone();
        // (The line may have been put behind other words since, or before them.)
        all.iter()
            .any(|(before, after)| is_told(&told, before, after))
    };
    if text.len() > LONG {
        py.detach(stands)
    } else {
        stands()
    }
}

// What harness/record/redaction.py calls.
#[pymodule(name = "hiding")]
pub mod part {
    #[pymodule_export]
    use super::{Hider, stands_for_a_value};
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_pattern_is_one_that_is_read() {
        let all = [
            &SERVICE,
            &MAIL,
            &SIGNED_IN,
            &SECRETS_NAME,
            &PEM,
            &KEY_BEGINS,
            &KEY_LINE,
            &LINE_END,
            &PASSWORD,
            &PAIR,
            &BASIC,
            &HOST_ENDS,
            &PART_ENDS,
            &NO_PORT,
            &BETWEEN_WORDS,
            &BETWEEN_NAMES,
            &PLACE,
            &FOLDERS,
            &NO_PLACE,
            &PLACE_PARTS,
        ];
        for pattern in all {
            LazyLock::force(pattern);
        }
        for behind in ["@", "api key", "x.y-z", "Pwd"] {
            let places = places(b"a+b(c", behind.as_bytes()).unwrap();
            assert_eq!(places.len(), if behind == "@" { 2 } else { 1 }, "{behind}");
        }
    }

    #[test]
    fn a_letter_that_is_two_is_neither_small_nor_large() {
        for plain in ["hello", "HELLO", "Hello", "ǅ", "ǅungla", "Hello World", "ß"] {
            assert!(is_plain(plain.as_bytes()), "{plain}");
        }
        for odd in ["ǅǅ", "ǅA", "aǅ", "heLLo", "密码", "a1"] {
            assert!(!is_plain(odd.as_bytes()), "{odd}");
        }
    }

    #[test]
    fn a_mark_is_known_by_what_stands_around_it() {
        let told = HashSet::from([b"key=\n;".to_vec(), b"a\nb".to_vec(), "é: \nz".into()]);
        for (before, after, known) in [
            ("key=", ";", true),
            ("my key=", "; x", true),
            ("key=", ".", false),
            ("a", "b", true),
            (" a", "b", false),
            ("né: ", "z", true),
            ("", "", false),
        ] {
            assert_eq!(
                is_told(&told, before.as_bytes(), after.as_bytes()),
                known,
                "{before}|{after}"
            );
        }
    }

    #[test]
    fn a_name_in_code_is_a_word_and_a_key_is_none() {
        for word in ["getUserById", "x509", "oauth2callback", "STAGING", "2024"] {
            assert!(is_word(word.as_bytes()), "{word}");
        }
        for key in ["aG9sZGVyIQ", "deadbeef0123", "xK7qZ", "123456789"] {
            assert!(!is_word(key.as_bytes()), "{key}");
        }
    }
}
