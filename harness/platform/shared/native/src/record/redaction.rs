// harness/platform/shared/native/src/record/redaction.rs
// Purpose: Takes secrets out of what a person is shown: the rules of harness/record/redaction.py, in the order
//   they are tried in, on one text or on every text of a nested record. A rule is tried only on a text
//   that holds a word every match of it has, all of those words being looked for at once.
// Used by: lib.rs (harness/record/redaction.py, whose header says what is found and what is not), entries/signals.rs.

use std::borrow::Cow;
use std::cell::Cell;
use std::collections::HashSet;
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use aho_corasick::{AhoCorasick, MatchKind};
use indexmap::IndexMap;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{IntoPyDict, PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::chars;
use crate::hash::Marks;
use crate::py::Text;
use crate::record::private_key;
use crate::sre::{Match, Regex, Subject, pattern};

// Values this short are not worth (and would be unsafe) to replace by exact match.
const MIN_KNOWN: usize = 8;
// How deep a record is read, as deep as Python's own calls would go.
const DEEPEST: usize = 990;
// A text longer than this is read while the server's other work goes on.
const LONG: usize = 4096;

// What follows a credential's name when it is merely being talked about.
const NOT_A_VALUE: &[&str] = &[
    "none",
    "null",
    "nil",
    "true",
    "false",
    "unset",
    "missing",
    "absent",
    "present",
    "empty",
    "set",
    "required",
    "invalid",
    "expired",
    "rejected",
    "refused",
    "denied",
    "removed",
    "redacted",
    "hidden",
    "masked",
    "yes",
    "no",
    "ok",
    "error",
    "failed",
    "undefined",
];

pattern!(PLACEHOLDER, r"^\[redacted[^\]]*\]$");
// What identifies a conversation or a run, not an owner's session.
pattern!(
    ID_LIKE,
    r"(?i)^(?:spec|run|call|cand|candidate|builder|thr|thread|ticket|conv|T)-"
);
pattern!(HEX, r"[0-9a-fA-F]+");
// Keys whose values only look like secrets: digests and identifiers the report exists to carry.
pattern!(
    NOT_SECRET_KEY,
    concat!(
        r"(?:sha\d*|digest|hash|checksum|fingerprint|_id$|^id$|tokens?_(?:in|out|used|ceiling|limit|count)",
        r"|(?:input|output|cached|cache|total|max|prompt|completion|reasoning)_tokens?$)"
    )
);
// Words that mean a string is about signing in; a mail's other tell-tales only count for digits that
// stand alone on their line.
pattern!(
    SIGNIN_CUE,
    concat!(
        r"(?i)\b(?:codes?|otp|pass-?codes?|verification|verify|verifying|sign[ -]?in|log[ -]?in|login|",
        r"one[ -]?time|2fa|mfa)\b"
    )
);
pattern!(
    MAIL_CUE,
    r"(?i)\b(?:expires? (?:in|after)|do not share|don'?t share|did(?: not|n'?t) request)\b"
);
// What makes a record line about a sign-in code: a sign-in word, a mail's code phrasing, or a value named as
// a code ("code": "482913", otp=482913). The bare word "code" ("experiment code") does not.
pattern!(
    SIGN_IN_LINE,
    concat!(
        r"(?i)\b(?:otp|pass-?codes?|verification|verify|verifying|sign[ -]?in|log[ -]?in|login|",
        r"one[ -]?time|2fa|mfa)\b",
        r#"|\b(?:\w*_)?(?:codes?|otp|pin|pass-?codes?)["']?\s*[:=]\s*["']?\d(?:[ -]?\d){3,7}\b"#
    )
);
// 4-8 digits, alone (``123 456`` and ``1234-5678`` allowed), not part of a word, a decimal, a version, a
// date, a host:port or a longer number.
pattern!(
    CODE_GROUP,
    r"(?<![\w.\-/@#$%+,])(?:\d{3,4}[ -]\d{3,4}|\d{4,8})(?![\w@/#%$]|[.\-:,]\d)"
);
// What the digits are the answer to, when it is not a code.
pattern!(
    COUNT_WORD,
    concat!(
        r"(?i)^(?:ports?|pids?|ppid|uid|gid|lines?|rows?|cols?|columns?|count|counts|total|size|sizes|bytes?|",
        r"tokens?_\w+|\w+_tokens|tokens|usd|cost|ids?|nr|num|number|ticket|issues?|pr|pulls?|bugs?|steps?|",
        r"rounds?|attempts?|versions?|ver|v|build|runs?|calls?|index|offset|limit|max|min|timeout|seq|rev|",
        r"revision|commit|pages?|retr(?:y|ies)|width|height|depth|elapsed|duration|ms|epoch|",
        r"\w+_(?:ms|id|ids|count|total|size|bytes|at|port|pid|usd|ts))$"
    )
);
// A name that says the digits ARE a code.
pattern!(
    CODE_WORD,
    r"(?i)^(?:\w*_)?(?:codes?|otp|pass-?codes?|pin|token|verification|2fa|mfa)$"
);
pattern!(
    UNIT_AFTER,
    concat!(
        r"(?i)^\s*(?:ms|msec|secs?|s|seconds?|min|mins|minutes?|hours?|hrs?|days?|bytes?|[kmgt]i?b|tokens?|",
        r"chars?|characters?|lines?|files?|rows?|requests?|calls?|items?|errors?|warnings?|tests?|times|",
        r"x|%|k|m|usd|dollars?|cents?|passed|failed|skipped|found|matches|entries|records|events|runs|users|",
        r"attempts|retries|hits|misses|total)\b|^\s*%"
    )
);
// A string about a failure: 4-5 digits there are most likely a provider's or program's error code ("HTTP 429,
// code 1302"), which a report must keep.
pattern!(
    ERROR_CONTEXT,
    concat!(
        r"(?i)\b(?:http|https|status|exit|errno|errors?|err|exception|failed|failure|traceback|rate[ -]?limit|",
        r"quota|limit|signal)\b"
    )
);
pattern!(
    DATE,
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
);
pattern!(LISTED, r"\d[:,]$");
pattern!(SIX, r"\d{6}");
pattern!(NOT_NAME, r"[^a-z0-9]+");

// What stands in for a match of a rule.
#[derive(Clone, Copy)]
enum How {
    // This, whatever was there.
    Put(&'static str),
    // The first group, then this.
    After(&'static str),
    // The name and what follows it, then this, unless its value is none.
    Header(&'static str),
    Session,
    Assignment,
    // "[redacted <name>]"
    Named,
}

struct Rule {
    name: String,
    find: Regex,
    how: How,
}

// The names of credentials in an environment, and a value after ``NAME=`` or ``NAME: ``: quoted, or up to a
// space, a quote or a separator.
const NAMES: &str = concat!(
    r"(?:(?:[A-Z][A-Z0-9]*_)*(?:API_?KEY|APIKEY|ACCESS_?KEY|SECRET_?KEY|SIGNING_?KEY|PRIVATE_?KEY|",
    r"SECRET|TOKEN|PASSWORD|PASSWD|PASSPHRASE|CREDENTIALS?|COOKIE|AUTH|APP_UP_SESSION|",
    r"SESSION_(?:ID|TOKEN|KEY|COOKIE|SECRET))|(?:[A-Z][A-Z0-9]*_)+KEY)",
    r"(?:_[A-Z0-9]+)*"
);
const VALUES: &str = concat!(
    r#"(?:(?P<ph>\[redacted[^\]\n]*\])|"(?P<dq>[^"\n]{4,})"|'(?P<sq>[^'\n]{4,})'|"#,
    r#"(?P<bare>[^\s"',;&<>]{6,}))"#
);

// (name, pattern, what stands in for it), APP being the product's own names, its earlier one with it. Order
// matters only where one match would hide another: longer, more specific shapes first.
const RULES: &[(&str, &str, How)] = &[
    (
        "setup_link",
        r#"(?i)(?:#|%23)setup(?:=|%3D)[^\s"'&<>)\]]+"#,
        How::Put("#setup=[redacted setup link]"),
    ),
    (
        "url_secret",
        concat!(
            r"(?i)([?&#](?:access_token|id_token|refresh_token|token|api_key|apikey|secret|client_secret|",
            r#"password|code_verifier|session|sid|auth|signature|sig)=)[^&\s"'<>)\]]+"#
        ),
        How::After("[redacted url_secret]"),
    ),
    (
        "oauth_code",
        r#"(?i)([?&#]code=)[^&\s"'<>)\]]{10,}"#,
        How::After("[redacted oauth_code]"),
    ),
    (
        "session_header",
        concat!(
            r"(?i)\b(?P<name>x-APP-session|APP[-_]session|x-api-key|api-key|x-auth-token|",
            r#"proxy-authorization)(?P<sep>\s*[:=]\s*)(?P<val>[^\r\n"',;]{4,})"#
        ),
        How::Header("[redacted header]"),
    ),
    // A cookie header carries several ``name=value`` pairs; the whole line goes, whoever the cookies belong
    // to.
    (
        "cookie_header",
        r#"(?i)\b(?P<name>set-cookie|cookie)(?P<sep>\s*[:=]\s*)(?P<val>[^\r\n"']{4,})"#,
        How::Header("[redacted header]"),
    ),
    (
        "authorization",
        concat!(
            r"(?i)\b(?P<name>authorization)(?P<sep>\s*[:=]\s*)",
            r#"(?P<val>(?:bearer|basic|token|digest)?\s*[^\s"',;]{4,})"#
        ),
        How::Header("[redacted authorization]"),
    ),
    // Needs a digit: "basic authentication" in prose is not a credential.
    (
        "bearer",
        r"(?i)\b(bearer|basic)\s+(?=[A-Za-z0-9._~+/=\-]*\d)[A-Za-z0-9._~+/=\-]{12,}",
        How::After(" [redacted token]"),
    ),
    (
        "verification_code",
        concat!(
            r"(?i)\b((?:verification|confirmation|security|one[- ]?time|sign[- ]?in|log[- ]?in|login|access|",
            r"email|e-mail|mail)\s+(?:code|pin|passcode|password)\b[^0-9\n]{0,60}?)\b\d(?:[ -]?\d){3,7}\b"
        ),
        How::After("[redacted code]"),
    ),
    (
        "verification_code",
        r"(?i)\b(code\s+(?:is|was|:|=)\s*)\d(?:[ -]?\d){4,7}\b",
        How::After("[redacted code]"),
    ),
    // A session or cookie id written as ``session=...``, ``sid: "..."``, ``session_id=...``: it goes whoever
    // owns it. (The owner session a report is being made for is also removed by value.)
    (
        "session_assign",
        concat!(
            r#"(?i)(?<![A-Za-z0-9])(?P<name>\\?["']?(?:APP[_-]?session|php_?sess_?id|jsession_?id|"#,
            r#"sess(?:ion)?[_-]?(?:id|token|key|cookie|secret)|session|sid)\\?["']?)"#,
            r#"(?P<sep>\s*[=:]\s*)(?P<q>\\?["']?)(?P<val>[A-Za-z0-9_\-.~+/]{8,})"#
        ),
        How::Session,
    ),
    // ``owner session <48 hex>``: the word "session" and a long id, nothing between.
    (
        "session_bare",
        concat!(
            r"(?i)\b(?P<name>APP[_-]?session|session(?:[ _-]?(?:id|token|key|cookie))?)\b(?P<sep>[ \t]+)",
            r#"(?P<q>["']?)(?P<val>[A-Za-z0-9_\-]{24,})\b"#
        ),
        How::Session,
    ),
    // A Z.ai key is ``<hex id>.<secret>``. The legacy "Compatible" key's id was 32 lowercase hex; a newer
    // "Coding Plan"/"Standard" key keeps the shape but its id may be longer and mixed case, so the id is
    // matched as 24 to 64 hex of either case. The ``.`` and an 8+ character secret are still required, so a
    // bare 32-hex git sha with no dot is not redacted. (Any ``sk-``-style Z.ai token is caught by the
    // ``api_key`` rule below.)
    (
        "zai_key",
        r"\b[0-9a-fA-F]{24,64}\.[A-Za-z0-9_\-]{8,}\b",
        How::Put("[redacted zai_key]"),
    ),
    // The owner's password, as the owner record stores it (harness.access.passwords).
    (
        "password_hash",
        r"\bscrypt\$\d{1,2}\$\d{1,2}\$\d\$[A-Za-z0-9+/]{8,}\$[A-Za-z0-9+/]{16,}",
        How::Put("[redacted password_hash]"),
    ),
    (
        "hx_grant",
        r"\bhx-[A-Za-z0-9_\-]{16,}\b",
        How::Put("[redacted hx_grant]"),
    ),
    (
        "anthropic_key",
        r"\bsk-ant-[0-9A-Za-z_\-]{8,}\b",
        How::Put("[redacted anthropic_key]"),
    ),
    (
        "api_key",
        r"\bsk-[A-Za-z0-9_\-]{16,}\b",
        How::Put("[redacted api_key]"),
    ),
    (
        "google_token",
        r"\b(?:ya29\.[A-Za-z0-9_\-]{20,}|1//[A-Za-z0-9_\-]{30,})",
        How::Put("[redacted google_token]"),
    ),
    (
        "package_token",
        concat!(
            r"\b(?:hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{30,}|glpat-[A-Za-z0-9_\-]{20,}|",
            r"pypi-[A-Za-z0-9_\-]{40,})\b"
        ),
        How::Put("[redacted package_token]"),
    ),
    (
        "env_credential",
        r"\b(?P<name>NAMES)(?P<sep>\s*[=:]\s*)VALUES",
        How::Assignment,
    ),
    // (A name is read from its first letter on only, or a long word would be gone over again from each of its own.)
    (
        "quoted_credential",
        concat!(
            r#"(?i)(?P<name>\\?["']?(?:api[_-]?key|apikey|secret|client[_-]?secret|password|passwd|passphrase|"#,
            r#"token|(?<![a-z_])[a-z_]*_token|authorization|cookie|private[_-]?key)\\?["']?)(?P<sep>\s*[:=]\s*)"#,
            r#"(?P<q>\\?["'])(?P<val>[^"'\\\n]{6,})(?P=q)"#
        ),
        How::Assignment,
    ),
];

// A key that says what its value is. Compared normalised: lowercase, "-" as "_".
const SECRET_KEY: &str = concat!(
    r"(?:^|_)(?:api_?key|apikey|secret|client_secret|password|passwd|passphrase|authorization|",
    r"proxy_authorization|cookie|set_cookie|credentials?|private_key|signing_key|access_key|",
    r"bearer|otp|passcode|verification_code|login_code|email_code|mail_code|sign_in_code|",
    r"session_token|session_cookie|APP_session|x_APP_session|x_api_key|setup_token|setup_link|",
    r"grant_token|plan_key|binding|smtp_password|password_hash|confirm_password|new_password|",
    r"current_password|new_code)(?:$|_)|(?:^|_)token$"
);

// Which of several patterns may find something in a text, told by the words they need.
struct Words {
    all: Option<AhoCorasick>,
    // The pattern each word is of.
    of: Vec<usize>,
    // The patterns that need none.
    always: u128,
}

impl Words {
    fn new<'a>(patterns: impl Iterator<Item = &'a Regex>) -> Result<Self, String> {
        let (mut words, mut of, mut always) = (Vec::new(), Vec::new(), 0);
        for (i, pattern) in patterns.enumerate() {
            if i >= 128 {
                return Err("too many patterns".into());
            }
            let Some(needs) = pattern.needs() else {
                always |= 1 << i;
                continue;
            };
            words.extend(needs.iter().cloned());
            of.resize(words.len(), i);
        }
        let all = AhoCorasick::builder()
            .ascii_case_insensitive(true)
            .build(&words)
            .map_err(|e| e.to_string())?;
        Ok(Words {
            all: (!words.is_empty()).then_some(all),
            of,
            always,
        })
    }

    // Returns: A bit for each pattern that may find something in ``of``.
    fn may(&self, of: &Subject<'_>) -> u128 {
        let mut may = self.always;
        if let Some(all) = &self.all {
            let plain = if of.text.is_ascii() {
                Cow::Borrowed(of.text)
            } else {
                Cow::Owned(of.plain())
            };
            for found in all.find_overlapping_iter(&*plain) {
                may |= 1 << self.of[found.pattern().as_usize()];
            }
        }
        may
    }
}

// The rules, with the secret scan's own shapes after them.
struct Rules {
    all: Vec<Rule>,
    words: Words,
}

type Shapes = Vec<(String, String)>;

struct Own {
    // The product's name and its earlier one, as a pattern.
    app: String,
    secret_key: Regex,
}

fn own() -> PyResult<&'static Own> {
    static OWN: pyo3::sync::PyOnceLock<Own> = pyo3::sync::PyOnceLock::new();
    Python::attach(|py| {
        OWN.get_or_try_init(py, || {
            let earlier: String = py
                .import("harness.runtime.legacy_names")?
                .getattr("LEGACY")?
                .extract()?;
            let app = format!("(?:haskap|{earlier})");
            let secret_key =
                Regex::new(&SECRET_KEY.replace("APP", &app), 0).map_err(PyValueError::new_err)?;
            Ok(Own { app, secret_key })
        })
        .map(|own| -> &'static Own { own })
    })
}

impl Rules {
    fn new(app: &str, shapes: &Shapes) -> Result<Self, String> {
        let mut all = Vec::new();
        for (name, pattern, how) in RULES {
            let pattern = pattern
                .replace("NAMES", &NAMES.replace("APP_UP", &app.to_uppercase()))
                .replace("VALUES", VALUES)
                .replace("APP", app);
            all.push(Rule {
                name: (*name).into(),
                find: Regex::new(&pattern, 0)?,
                how: *how,
            });
        }
        for (name, pattern) in shapes {
            all.push(Rule {
                name: name.clone(),
                find: Regex::new(pattern, 0)?,
                how: How::Named,
            });
        }
        let words = Words::new(all.iter().map(|r| &r.find))?;
        Ok(Rules { all, words })
    }

    // Returns: The rules with the shapes ``shapes``, made once for the same ones.
    fn of(py: Python<'_>, shapes: Shapes) -> PyResult<Arc<Self>> {
        static MADE: Mutex<Option<(Shapes, Arc<Rules>)>> = Mutex::new(None);
        let app = &own()?.app;
        let mut made = MADE.lock_py_attached(py).unwrap_or_else(|e| e.into_inner());
        if let Some((of, rules)) = &*made
            && *of == shapes
        {
            return Ok(rules.clone());
        }
        let rules = Arc::new(Rules::new(app, &shapes).map_err(PyValueError::new_err)?);
        *made = Some((shapes, rules.clone()));
        Ok(rules)
    }
}

// Returns: Whether what follows a credential's name is a placeholder or an answer ("missing", "[redacted]",
//   "$VAR", "<...>", masks, fewer than 6 characters), not a credential.
fn benign(value: &[u8]) -> bool {
    let quote = chars::one_of("\"'");
    let v = chars::rstrip(chars::lstrip(chars::strip(value), &quote), &quote);
    is_answer(v)
        || PLACEHOLDER.begins(v)
        || v.first().is_some_and(|c| b"$<{%".contains(c))
        || v.iter().all(|c| b"*xX.-".contains(c))
        || chars::len(v) < 6
}

fn is_answer(value: &[u8]) -> bool {
    let low = chars::lowered(value);
    NOT_A_VALUE.iter().any(|w| w.as_bytes() == low)
}

// Returns: Whether a key's name says its value is a secret (api_key, password, token, ...), compared
//   lowercase with "-" and spaces as "_", and not a digest, id or token count.
pub fn secret_key(key: &[u8]) -> PyResult<bool> {
    let mut k = chars::lowered(key);
    for c in &mut k {
        if matches!(c, b'-' | b' ') {
            *c = b'_';
        }
    }
    let of = Subject::new(&k);
    Ok(own()?.secret_key.find(&of, 0).is_some() && NOT_SECRET_KEY.find(&of, 0).is_none())
}

// Returns: What stands in for the value of a key that names a secret.
fn stand_in(key: &[u8]) -> Vec<u8> {
    let name = NOT_NAME.put(&chars::lowered(key), "_");
    let bare = chars::one_of("_");
    let name = chars::cut(chars::rstrip(chars::lstrip(&name, &bare), &bare), 40);
    [b"[redacted ", name, b"]"].concat()
}

// Returns: The whole number the four digits ``digits`` are, of any script.
fn year(digits: &[u8]) -> u32 {
    chars::each(digits).fold(0, |n, (_, c)| n * 10 + chars::digit(c))
}

// Decides whether a digit group in a sign-in-related string is not a code: an 8-digit date, a number
//   followed by a unit, part of a list or time, a value named by a count word or written directly after
//   `name:`/`name=`, a short number in an error message, or a year. Digits alone on their line are a code
//   unless they form a date.
// Returns: Whether to keep the digits.
fn keeps_digits(group: &[u8], before: &[u8], after: &[u8], errorish: bool, own_line: bool) -> bool {
    let mut digits = Vec::new();
    for (_, c) in chars::each(group).filter(|(_, c)| chars::is_digit(*c)) {
        chars::push(&mut digits, c);
    }
    let many = chars::len(&digits);
    if many == 8 && DATE.is_all(&digits) {
        return true;
    }
    if own_line {
        return false;
    }
    // (No unit is as long as that: what follows on a long line is not looked at for each number.)
    let after = chars::cut(chars::lstrip(after, chars::is_space), 16);
    if UNIT_AFTER.begins(after) || LISTED.is_in(chars::end(before, 2)) {
        return true;
    }
    // The word before them, with quotes, spaces and a ``:``, ``=`` or ``#`` between at most.
    let near = chars::rstrip(before, chars::is_space);
    let sign = near.last().is_some_and(|c| b":=#".contains(c));
    let direct = sign && near.len() == before.len();
    let near = if sign { &near[..near.len() - 1] } else { near };
    let near = chars::rstrip(chars::rstrip(near, chars::is_space), chars::one_of("\"'\\"));
    let word = &near[chars::rstrip(near, chars::is_word).len()..];
    let code = CODE_WORD.begins(word);
    if !word.is_empty() && !code && (direct || COUNT_WORD.begins(word)) {
        return true;
    }
    many <= 5 && errorish || many == 4 && (1900..=2100).contains(&year(&digits)) && !code
}

type Counts = IndexMap<String, u64>;

fn count(counts: &mut Counts, name: &str, n: usize) {
    if n > 0 {
        *counts.entry(name.into()).or_default() += n as u64;
    }
}

// Which texts were read before and held nothing to take out: a page that is asked for again and again is nearly all
// such texts. Kept as 128 bits of each, made with keys of this process alone, so that nobody can write a text that
// passes for another; never the text. They are of the text and of all that a Cleaner goes by, so one that knows
// another secret takes nothing for read.
struct Read {
    marks: Marks,
    // The last ones added, and those before them, which go when the last are many.
    held: Mutex<[HashSet<u128>; 2]>,
}

static READ: LazyLock<Read> = LazyLock::new(|| Read {
    marks: Marks::new(),
    held: Mutex::default(),
});
// How many of the last are kept, and the shortest text that is: a shorter one is read as fast as it is looked up.
const MOST_READ: usize = 16_384;
const SHORTEST: usize = 16;

impl Read {
    fn has(&self, mark: u128) -> bool {
        let held = self.held.lock().unwrap_or_else(PoisonError::into_inner);
        held.iter().any(|h| h.contains(&mark))
    }

    fn add(&self, mark: u128) {
        let mut held = self.held.lock().unwrap_or_else(PoisonError::into_inner);
        if held[0].len() >= MOST_READ {
            held[1] = std::mem::take(&mut held[0]);
        }
        held[0].insert(mark);
    }
}

// What is taken out: the exact secret values known, and what the rules find.
struct Cleaner {
    // What it goes by, for READ.
    mark: u128,
    known: Option<AhoCorasick>,
    rules: Arc<Rules>,
    // Sign-in codes only on a line about signing in (harness.context.project_sources: records full of numbers).
    lines: bool,
    // Whether sign-in codes are taken out at all: the rules by their name below, and the digits they may be.
    codes: bool,
}

const CODES: &str = "verification_code";

impl Cleaner {
    // Returns: What ``text`` gives, a text that held nothing before not read again.
    fn once(&self, text: &[u8], counts: &mut Counts) -> Option<Vec<u8>> {
        if text.len() < SHORTEST {
            return self.text(text, counts);
        }
        let mark = READ.marks.of((self.mark, text));
        if READ.has(mark) {
            return None;
        }
        let new = self.text(text, counts);
        if new.is_none() && counts.is_empty() {
            READ.add(mark);
        }
        new
    }

    // Returns: ``text`` with each secret found replaced: known values first, then the rules, the secret scan's
    //   shapes, and sign-in codes when the text talks about signing in or reads like a sign-in mail;
    //   None where nothing is. Adds each replacement to ``counts``.
    fn text(&self, text: &[u8], counts: &mut Counts) -> Option<Vec<u8>> {
        let mut out: Option<Vec<u8>> = None;
        if let Some(known) = &self.known {
            let mut n = 0;
            let mut new = Vec::new();
            known.replace_all_with_bytes(text, &mut new, |_, _, new| {
                new.extend_from_slice(b"[redacted known secret]");
                n += 1;
                true
            });
            count(counts, "known_secret", n);
            if n > 0 {
                out = Some(new);
            }
        }
        // (A whole key, or what was cut of one: before all others, which might take its first line alone.)
        if let Some((new, n)) = private_key::without(out.as_deref().unwrap_or(text)) {
            count(counts, "private_key_block", n);
            out = Some(new);
        }
        let mut may = None;
        for (i, rule) in self.rules.all.iter().enumerate() {
            let new = {
                let now = out.as_deref().unwrap_or(text);
                let of = std::cell::OnceCell::new();
                let of = || of.get_or_init(|| Subject::new(now));
                let may = *may.get_or_insert_with(|| self.rules.words.may(of()));
                if may >> i & 1 == 0 || !self.codes && rule.name == CODES {
                    continue;
                }
                rule.on(of(), counts)
            };
            if new.is_some() {
                (out, may) = (new, None);
            }
        }
        if self.codes
            && let Some(new) = self.sign_in_codes(text, out.as_deref().unwrap_or(text), counts)
        {
            out = Some(new);
        }
        out
    }

    // Replaces standalone 4-8 digit groups in a string about signing in.
    // Inputs: original decides the context (sign-in cue, error context); text is what is cleaned.
    // Returns: The cleaned text, None where it is as it was. Digits on their own line are replaced even
    //   without a cue; counts, ids, ports, sizes, versions, dates and error codes keep their digits.
    fn sign_in_codes(&self, original: &[u8], text: &[u8], counts: &mut Counts) -> Option<Vec<u8>> {
        static CUES: LazyLock<Option<Words>> =
            LazyLock::new(|| Words::new([&*SIGNIN_CUE, &*MAIL_CUE].into_iter()).ok());
        let was = Subject::new(original);
        let may = CUES.as_ref().map_or(3, |words| words.may(&was));
        let cue = may & 1 != 0 && SIGNIN_CUE.find(&was, 0).is_some();
        let mail = || may & 2 != 0 && MAIL_CUE.find(&was, 0).is_some();
        if !(cue || mail()) {
            return None;
        }
        if self.lines && SIGN_IN_LINE.find(&was, 0).is_none() && !mail() {
            return None;
        }
        let errorish = ERROR_CONTEXT.find(&was, 0).is_some();
        let of = Subject::new(text);
        let mut n = 0;
        // (The line that the last ones were on, whose ends are not looked for again, and where what is in it
        // begins and ends without the spaces around it.)
        let (mut from, mut to) = (0, 0);
        let (mut first, mut last) = (0, 0);
        let (new, _) = CODE_GROUP.sub(&of, |m| {
            let (start, end) = (of.byte(m.start()), of.byte(m.end()));
            if to == 0 || end > to {
                from = memchr::memrchr(b'\n', &text[..start]).map_or(0, |i| i + 1);
                to = memchr::memchr(b'\n', &text[end..]).map_or(text.len(), |i| end + i);
                let line = &text[from..to];
                first = to - chars::lstrip(line, chars::is_space).len();
                last = from + chars::rstrip(line, chars::is_space).len();
            }
            let (before, after) = (&text[from..start], &text[end..to]);
            let own_line = first >= start && last <= end;
            if !(cue || own_line)
                || keeps_digits(&text[start..end], before, after, errorish, own_line)
            {
                return None;
            }
            n += 1;
            Some(b"[redacted code]".into())
        });
        count(counts, CODES, n);
        new
    }
}

impl Rule {
    // Returns: ``of`` with what the rule finds replaced, None where it finds nothing to replace.
    fn on(&self, of: &Subject<'_>, counts: &mut Counts) -> Option<Vec<u8>> {
        let text = |m: &Match, name: &str| -> &[u8] {
            let group = self.find.named(name);
            group.and_then(|g| m.text(g, of)).unwrap_or_default()
        };
        let mut done = 0;
        let (new, all) = self.find.sub(of, |m| {
            let new = match self.how {
                How::Put(new) => new.into(),
                How::Named => format!("[redacted {}]", self.name).into(),
                How::After(new) => [m.text(1, of).unwrap_or_default(), new.as_bytes()].concat(),
                How::Header(new) if !benign(text(m, "val")) => {
                    [text(m, "name"), text(m, "sep"), new.as_bytes()].concat()
                }
                How::Header(_) => return None,
                How::Session => {
                    let (val, sep, q) = (text(m, "val"), text(m, "sep"), text(m, "q"));
                    if is_answer(val) || ID_LIKE.begins(val) {
                        return None;
                    }
                    let digit = val.iter().any(u8::is_ascii_digit);
                    let long = chars::len(val);
                    if !(digit || HEX.is_all(val) || long >= 24)
                        || !sep.contains(&b'=') && q.is_empty() && !(digit && long >= 16)
                    {
                        return None;
                    }
                    [text(m, "name"), sep, q, b"[redacted session]"].concat()
                }
                How::Assignment => {
                    let val = ["val", "ph", "dq", "sq", "bare"].map(|g| text(m, g));
                    let val = val.into_iter().find(|v| !v.is_empty()).unwrap_or_default();
                    if benign(val) {
                        return None;
                    }
                    let quote = match text(m, "q") {
                        b"" if !text(m, "dq").is_empty() => b"\"",
                        b"" if !text(m, "sq").is_empty() => b"'",
                        q => q,
                    };
                    let (name, sep) = (text(m, "name"), text(m, "sep"));
                    [name, sep, quote, b"[redacted credential]", quote].concat()
                }
            };
            done += 1;
            Some(new)
        });
        match self.how {
            How::Session => count(counts, "session_id", done),
            How::Assignment => count(counts, &self.name, done),
            // (A header left as it is counts here too, as it always has.)
            _ => count(counts, &self.name, all),
        }
        new
    }
}

// Replaces secrets in text and in nested records. `counts` maps each rule's name to how many values it
// replaced, so a report can state what was removed (never the values).
#[pyclass(name = "Redactor", module = "harness.record.redaction", frozen)]
pub struct Redactor {
    cleaner: Cleaner,
    // Which rules it has: the library's (build.rs) and the secret scan's.
    rules: String,
    counts: Mutex<Counts>,
}

type Any<'py> = Bound<'py, PyAny>;

// A text that stands in a list, as it is now and as it was, and how what it becomes is put back.
type Placed<'py> = (Text, Text, Box<dyn Fn(Text) -> PyResult<()> + 'py>);

// Takes out of ``texts``, which follow each other, what of a private key goes on from one to the next.
fn tie_texts(texts: &[Placed<'_>]) -> PyResult<()> {
    let all: Vec<_> = texts
        .iter()
        .map(|(now, was, _)| (now.as_ref(), was.as_ref()))
        .collect();
    for (i, new) in private_key::over(&all) {
        texts[i].2(Text::part(&new))?;
    }
    Ok(())
}

// Takes that out of list ``all``, which was ``before``: of its texts, or, of its objects, what each of them has under one name,
//   those of one step for themselves (private_key::tie, of Python's own).
fn tie(all: &Bound<'_, PyList>, before: &Any<'_>) -> PyResult<()> {
    let mut rows: IndexMap<(Text, Text), Vec<Placed<'_>>> = IndexMap::new();
    for (i, was) in before.try_iter()?.enumerate() {
        let (was, x) = (was?, all.get_item(i)?);
        if let (Ok(now), Ok(was)) = (x.extract::<Text>(), was.extract::<Text>()) {
            let all = all.clone();
            let put = move |new: Text| all.set_item(i, new);
            rows.entry(Default::default())
                .or_default()
                .push((now, was, Box::new(put)));
        } else if let (Ok(x), Ok(was)) = (x.cast::<PyDict>(), was.cast::<PyDict>()) {
            let step = was.get_item("step")?.and_then(|s| s.extract::<Text>().ok());
            for (k, was) in was.iter() {
                // (A name with a secret in it is another now.)
                let now = x.get_item(&k)?.and_then(|now| now.extract::<Text>().ok());
                if let (Ok(name), Some(now), Ok(was)) =
                    (k.extract::<Text>(), now, was.extract::<Text>())
                {
                    let x = x.clone();
                    let put = move |new: Text| x.set_item(&k, new);
                    let of = (name, step.clone().unwrap_or_default());
                    rows.entry(of).or_default().push((now, was, Box::new(put)));
                }
            }
        }
    }
    rows.values().try_for_each(|texts| tie_texts(texts))
}

// Returns: The lines of ``hunk`` (host/deliverables.rs: [kind, number, number, text] each).
fn lines_of<'py>(hunk: &Any<'py>) -> Option<Bound<'py, PyList>> {
    let lines = hunk.cast::<PyDict>().ok()?.get_item("lines").ok()??;
    lines.cast_into::<PyList>().ok()
}

// Takes what of a private key is in the lines of ``hunks``, a changed file's, which were ``before``, out of them: of a key's first
//   line only some of them may say that it is one, or none.
fn tie_hunks(hunks: &Any<'_>, before: &Any<'_>) -> PyResult<()> {
    let (Ok(hunks), Ok(before)) = (hunks.cast::<PyList>(), before.cast::<PyList>()) else {
        return Ok(());
    };
    let text = |line: &Any<'_>| line.get_item(3).ok()?.extract::<Text>().ok();
    let mut texts: Vec<Placed<'_>> = Vec::new();
    for (hunk, was) in hunks.iter().zip(before.iter()) {
        let (Some(lines), Some(was)) = (lines_of(&hunk), lines_of(&was)) else {
            continue;
        };
        let first = texts.len();
        for (line, was) in lines.iter().zip(was.iter()) {
            if let (Some(now), Some(was)) = (text(&line), text(&was)) {
                texts.push((now, was, Box::new(move |new: Text| line.set_item(3, new))));
            }
        }
        let all: Vec<&[u8]> = texts[first..]
            .iter()
            .map(|(now, ..)| now.as_ref())
            .collect();
        for (.., put) in &texts[first..first + private_key::amid(&all)] {
            put(private_key::MARK.into())?;
        }
    }
    tie_texts(&texts)
}

impl Redactor {
    // Returns: ``s`` as free_text gives it: itself where nothing in it is a secret. (What it replaces is not counted.)
    pub fn cleaned<'a>(&self, s: &'a str) -> Cow<'a, str> {
        match self.cleaner.once(s.as_bytes(), &mut Counts::new()) {
            Some(new) => String::from_utf8_lossy(&new).into_owned().into(),
            None => s.into(),
        }
    }

    // Returns: ``s`` cleaned: itself where nothing in it is a secret.
    fn clean<'py>(&self, s: &Bound<'py, PyString>) -> PyResult<Any<'py>> {
        let py = s.py();
        let held;
        let text = match s.to_str() {
            Ok(sound) => sound.as_bytes(),
            Err(_) => {
                held = s.extract::<Text>()?;
                held.as_ref()
            }
        };
        let mut counts = Counts::new();
        let new = if text.len() > LONG {
            py.detach(|| self.cleaner.once(text, &mut counts))
        } else {
            self.cleaner.once(text, &mut counts)
        };
        if !counts.is_empty() {
            let mut all = self
                .counts
                .lock_py_attached(py)
                .unwrap_or_else(|e| e.into_inner());
            for (name, n) in counts {
                *all.entry(name).or_default() += n;
            }
        }
        Ok(match new {
            Some(new) => Text::part(&new).into_pyobject(py)?.into_any(),
            None => s.clone().into_any(),
        })
    }

    fn note(&self, py: Python<'_>, name: &str) {
        let mut all = self
            .counts
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        count(&mut all, name, 1);
    }

    // Returns: ``obj`` with every text of it cleaned; with ``key`` (the name it stands under, "" for none) also
    //   what a name says is a secret.
    // ``of_key``: set where a text of it names a private key, whose lines may be in the texts beside it.
    fn walk<'py>(
        &self,
        obj: &Any<'py>,
        key: Option<&Any<'py>>,
        deep: usize,
        of_key: &Cell<bool>,
    ) -> PyResult<Any<'py>> {
        let py = obj.py();
        if deep > DEEPEST {
            return Err(PyRecursionError::new_err(
                "maximum recursion depth exceeded",
            ));
        }
        if let Ok(text) = obj.cast::<PyString>() {
            if let Some(key) = key
                && let Some(new) = self.named(text, key)?
            {
                return Ok(Text::part(&new).into_pyobject(py)?.into_any());
            }
            if !of_key.get() {
                of_key.set(match text.to_str() {
                    Ok(sound) => private_key::is_named(sound.as_bytes()),
                    Err(_) => private_key::is_named(text.extract::<Text>()?.as_ref()),
                });
            }
            return self.clean(text);
        }
        if let Ok(all) = obj.cast::<PyDict>() {
            let out = PyDict::new(py);
            for (k, v) in all.iter() {
                let name = match k.cast::<PyString>() {
                    Ok(name) => self.clean(name)?,
                    Err(_) => k.clone(),
                };
                out.set_item(name, self.walk(&v, key.map(|_| &k), deep + 1, of_key)?)?;
            }
            if let Some(hunks) = out.get_item("hunks")? {
                let was = all.get_item("hunks")?;
                was.map_or(Ok(()), |was| tie_hunks(&hunks, &was))?;
            }
            return Ok(out.into_any());
        }
        if obj.is_instance_of::<PyList>() || obj.is_instance_of::<PyTuple>() {
            let (out, had) = (PyList::empty(py), of_key.replace(false));
            for v in obj.try_iter()? {
                out.append(self.walk(&v?, key, deep + 1, of_key)?)?;
            }
            if of_key.get() {
                tie(&out, obj)?;
            }
            of_key.set(had || of_key.get());
            return Ok(out.into_any());
        }
        if let Some(key) = key
            && (obj.is_instance_of::<PyInt>() || obj.is_instance_of::<PyFloat>())
            && !obj.is_instance_of::<PyBool>()
        {
            let name = key.str()?.extract::<Text>()?;
            if !name.is("") && secret_key(name.as_ref())? {
                self.note(py, "secret_key");
                return Ok(Text::part(&stand_in(name.as_ref()))
                    .into_pyobject(py)?
                    .into_any());
            }
        }
        Ok(obj.clone())
    }

    // Returns: What stands in for ``text`` because of the key it stands under, None where that says nothing.
    fn named<'py>(&self, text: &Bound<'py, PyString>, key: &Any<'py>) -> PyResult<Option<Vec<u8>>> {
        let is_text = key.is_instance_of::<PyString>();
        let name = key.str()?.extract::<Text>()?;
        if is_text && name.is("") {
            return Ok(None);
        }
        let value = text.extract::<Text>()?;
        let value = value.as_ref();
        if !value.is_empty()
            && secret_key(name.as_ref())?
            && !PLACEHOLDER.begins(value)
            && !is_answer(value)
        {
            self.note(text.py(), "secret_key");
            return Ok(Some(stand_in(name.as_ref())));
        }
        // A sign-in code under a key that says so ("code": "482913"): only the digits a code is, so an exit code
        // or an error code of a few digits under another key stays.
        if self.cleaner.codes
            && is_text
            && CODE_WORD.begins(name.as_ref())
            && SIX.is_all(chars::strip(value))
        {
            self.note(text.py(), CODES);
            return Ok(Some(b"[redacted code]".into()));
        }
        Ok(None)
    }
}

#[pymethods]
impl Redactor {
    // Inputs: known are exact secret values to remove (shorter than MIN_KNOWN are ignored); sign_in_lines: digit
    //   groups count as sign-in codes only on a line about signing in; codes=False: none do.
    #[new]
    #[pyo3(signature = (known=None, *, sign_in_lines=false, codes=true))]
    fn new(
        py: Python<'_>,
        known: Option<&Any<'_>>,
        sign_in_lines: bool,
        codes: bool,
    ) -> PyResult<Self> {
        let mut values: Vec<Text> = Vec::new();
        if let Some(known) = known {
            for v in known.try_iter()? {
                if let Ok(v) = v?.cast::<PyString>() {
                    values.push(v.extract()?);
                }
            }
        }
        values.retain(|v| chars::len(v.as_ref()) >= MIN_KNOWN);
        values.sort_by_key(|v| std::cmp::Reverse(chars::len(v.as_ref())));
        let made = AhoCorasick::builder()
            .match_kind(MatchKind::LeftmostFirst)
            .build(&values)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        // The secret scan's own patterns.
        let mut shapes = Shapes::new();
        let scan = py.import("harness.checks.secrets")?;
        for one in scan.getattr("_COMPILED")?.try_iter()? {
            let (name, find): (String, Any<'_>) = one?.extract()?;
            shapes.push((name, find.getattr("pattern")?.extract()?));
        }
        let known: Vec<&[u8]> = values.iter().map(AsRef::as_ref).collect();
        let scan = shapes.iter().flat_map(|(name, find)| [name, find]);
        let scan = { scan.flat_map(|s| s.bytes().chain([0])) }
            .fold(0xcbf2_9ce4_8422_2325_u64, |all, b| {
                (all ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3)
            });
        Ok(Redactor {
            rules: format!(
                "{}{scan:016x}{}",
                env!("HASKAP_RULES"),
                if codes { "" } else { "-" }
            ),
            cleaner: Cleaner {
                mark: READ.marks.of((known, &shapes, sign_in_lines, codes)),
                known: (!values.is_empty()).then_some(made),
                rules: Rules::of(py, shapes)?,
                lines: sign_in_lines,
                codes,
            },
            counts: Mutex::default(),
        })
    }

    // Returns: `s` with each secret found replaced by a "[redacted ...]" placeholder.
    fn text<'py>(&self, s: &Any<'py>) -> PyResult<Any<'py>> {
        if !s.is_truthy()? {
            return Ok(s.clone());
        }
        self.clean(s.cast::<PyString>()?)
    }

    // Returns: `obj` with the same shape: every string cleaned with `text`, dict keys cleaned, a non-empty string
    //   or a number under a secret-named key replaced whatever it looks like, a 6-digit string under a
    //   code-named key replaced; tuples become lists.
    fn value<'py>(&self, obj: &Any<'py>) -> PyResult<Any<'py>> {
        let none = PyString::new(obj.py(), "").into_any();
        self.walk(obj, Some(&none), 0, &Cell::default())
    }

    // Returns: `obj` with secret shapes and held values removed from every string, and nothing else touched: no key
    //   name decides anything, so counts, ids and digests stay exactly as they were. For page payloads with
    //   many free-text fields. Tuples become lists.
    pub fn free_text<'py>(&self, obj: &Any<'py>) -> PyResult<Any<'py>> {
        self.walk(obj, None, 0, &Cell::default())
    }

    // Returns: Which rules it goes by: another word when any of them changed.
    #[getter]
    pub fn rules(&self) -> &str {
        &self.rules
    }

    #[getter]
    fn counts<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let all = self
            .counts
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        all.clone().into_py_dict(py)
    }

    // Returns: {"values_removed": total, "by_rule": counts}.
    fn summary<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let by_rule = self.counts(py)?;
        let all = self
            .counts
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        let out = PyDict::new(py);
        out.set_item("values_removed", all.values().sum::<u64>())?;
        out.set_item("by_rule", by_rule)?;
        Ok(out)
    }
}

#[pymodule(name = "redaction")]
pub mod part {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::Redactor;

    // Returns: ``text`` without any private key or part of one, as every other text that is cleaned.
    #[pyfunction]
    fn without_keys(text: crate::py::Text) -> crate::py::Text {
        match crate::record::private_key::without(text.as_ref()) {
            Some((new, _)) => crate::py::Text::part(&new),
            None => text,
        }
    }

    // Returns: Whether a key name says its value is a secret.
    #[pyfunction]
    fn secret_key(key: &Bound<'_, PyAny>) -> PyResult<bool> {
        super::secret_key(key.str()?.extract::<crate::py::Text>()?.as_ref())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sre::IGNORECASE;

    // What was read is kept up to a bound, the last of it always there, and each Cleaner's apart.
    #[test]
    fn texts_read_are_kept_within_a_bound() {
        let read = Read {
            marks: Marks::new(),
            held: Mutex::default(),
        };
        for i in 0..3 * MOST_READ {
            read.add(read.marks.of((1_u128, i)));
            assert!(read.has(read.marks.of((1_u128, i))) && !read.has(read.marks.of((2_u128, i))));
        }
        assert!(!read.has(read.marks.of((1_u128, 0_usize))));
        assert!(read.has(read.marks.of((1_u128, 2 * MOST_READ))));
        let held = read.held.lock().unwrap();
        assert!(held.iter().all(|h| h.len() <= MOST_READ));
    }

    #[test]
    fn every_pattern_is_one_that_is_read() {
        for one in [
            &PLACEHOLDER,
            &ID_LIKE,
            &HEX,
            &NOT_SECRET_KEY,
            &SIGNIN_CUE,
            &MAIL_CUE,
            &SIGN_IN_LINE,
            &CODE_GROUP,
            &COUNT_WORD,
            &CODE_WORD,
            &UNIT_AFTER,
            &ERROR_CONTEXT,
            &DATE,
            &LISTED,
            &SIX,
            &NOT_NAME,
        ] {
            let _: &Regex = one;
        }
        let rules = Rules::new("(?:haskap|earlier)", &Vec::new()).unwrap();
        // (Every rule has a word to look for, or each text would be searched for it.)
        assert_eq!(rules.words.always, 0);
        Regex::new(&SECRET_KEY.replace("APP", "(?:haskap|earlier)"), IGNORECASE).unwrap();
    }
}
