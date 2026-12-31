// harness/platform/shared/native/src/checks/version_ranges.rs
// Purpose: Which release of a package a dependency's version rule would install: the newest one it allows.
// Used by: harness/checks/version_ranges.py.
//
// Reads the rules of requirement files, pyproject.toml, package.json, Cargo.toml and Gemfile as one small
// language of comparisons. What it does not understand is said, never guessed. A number may be of any length.

use std::cmp::Ordering;

use pyo3::prelude::*;
use pyo3::types::{PyInt, PyTuple};

use crate::checks::plain_digits;
use crate::pyre::{Halves, Lazy, Re, is_digit, is_space, strip};

// What follows the numbers of a release that is not a trial one: build metadata, and Python's post-releases.
static FINAL: Lazy = Lazy::new(|| Re::new(r"^(\+.*|[.\-_]?(post|rev|r)[.\-_]?\d*(\+.*)?)?\Z", "i"));
static WORD: Lazy = Lazy::new(|| Re::new(r"\d+|[A-Za-z]+", ""));
static SPAN: Lazy = Lazy::new(|| Re::new(r"(\S+)\s+-\s+(\S+)", ""));

// A whole number of any length, its digits.
#[derive(Clone, PartialEq, Eq)]
struct Number(String);

impl Ord for Number {
    fn cmp(&self, other: &Self) -> Ordering {
        let size = self.0.len().cmp(&other.0.len());
        size.then_with(|| self.0.cmp(&other.0))
    }
}

impl PartialOrd for Number {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Number {
    fn of(digits: &str) -> Number {
        Number(plain_digits(digits))
    }

    fn is_zero(&self) -> bool {
        self.0 == "0"
    }

    // Returns: The next number.
    fn next(&self) -> Number {
        let kept = self.0.trim_end_matches('9');
        let nines = self.0.len() - kept.len();
        let mut out: Vec<char> = kept.chars().collect();
        match out.pop() {
            Some(last) => out.push(char::from(last as u8 + 1)),
            None => out.push('1'),
        }
        out.extend(std::iter::repeat_n('0', nines));
        Number(out.into_iter().collect())
    }

    fn told<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        py.get_type::<PyInt>().call1((&self.0,))
    }
}

#[derive(Clone, PartialEq, Eq, PartialOrd, Ord)]
enum Word {
    Number(Number),
    Letters(String),
}

// A version as something to compare: its numbers (its epoch first, without zeros at the end), whether it is a
// final release, and what follows them that sets it apart (rc.1, post1).
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord)]
struct Key(Vec<Number>, bool, Vec<Word>);

// Returns: The numbers at the start of ``text`` ("1.2.3"), and what follows them; None when it starts with none.
fn numbers(text: &str) -> Option<(Vec<&str>, &str)> {
    let digits = |text: &str| text.find(|c| !is_digit(c)).unwrap_or(text.len());
    let (mut out, mut rest) = (vec![], text);
    loop {
        let end = digits(rest);
        if end == 0 {
            return None;
        }
        out.push(&rest[..end]);
        rest = &rest[end..];
        match rest.strip_prefix('.') {
            Some(more) if digits(more) > 0 => rest = more,
            _ => return Some((out, rest)),
        }
    }
}

// Returns: The epoch, the numbers and the rest of the version ``text`` ("v1!2.0rc1"), None when it is none.
fn parts(text: &str) -> Option<(&str, Vec<&str>, &str)> {
    let text = text.trim_start_matches(['v', 'V', '=']);
    let (first, rest) = numbers(text)?;
    let epoch = rest.strip_prefix('!').filter(|_| first.len() == 1);
    let (epoch, found, rest) = match epoch.and_then(numbers) {
        Some((found, rest)) => (first[0], found, rest),
        None => ("0", first, rest),
    };
    (!rest.contains('\n')).then_some((epoch, found, rest))
}

fn key(version: &str) -> Option<Key> {
    let (epoch, found, rest) = parts(strip(version))?;
    let mut numbers = vec![Number::of(epoch)];
    numbers.extend(found.into_iter().map(Number::of));
    while numbers.len() > 1 && numbers.last().is_some_and(Number::is_zero) {
        numbers.pop();
    }
    let before = rest.split('+').next().unwrap_or_default();
    let words = WORD.texts(before).into_iter().map(|w| {
        if w.starts_with(is_digit) {
            Word::Number(Number::of(w))
        } else {
            Word::Letters(w.to_ascii_lowercase())
        }
    });
    Some(Key(numbers, FINAL.is_in(rest), words.collect()))
}

#[derive(Clone, Copy, PartialEq)]
enum Op {
    AtLeast,
    AtMost,
    Above,
    Below,
    Is,
    IsNot,
}

impl Op {
    fn holds(self, have: &Key, want: &Key) -> bool {
        match self {
            Op::AtLeast => have >= want,
            Op::AtMost => have <= want,
            Op::Above => have > want,
            Op::Below => have < want,
            Op::Is => have == want,
            Op::IsNot => have != want,
        }
    }
}

// Returns: The key of ``numbers`` with the one at ``at`` one higher and nothing after it.
fn after(numbers: &[Number], at: usize) -> Key {
    let mut out = vec![Number("0".into())];
    out.extend_from_slice(&numbers[..at]);
    out.push(numbers[at].next());
    Key(out, true, vec![])
}

// Returns: The comparisons one term of a rule stands for: ``op`` as written ("" for none) on ``text``, as
//   ``style`` (newest) reads it. Errors: ``text``, when it is not understood.
fn comparisons(op: &str, text: &str, style: &str) -> Result<Vec<(Op, Key)>, String> {
    let unread = || Err(text.to_string());
    let all: Vec<&str> = text.trim_start_matches(['v', 'V']).split('.').collect();
    let is_wild = |part: &&str| matches!(*part, "x" | "X" | "*");
    let fixed = &all[..all.iter().position(is_wild).unwrap_or(all.len())];
    let wild = fixed.len() < all.len();
    if wild && fixed.is_empty() {
        return Ok(vec![]);
    }
    let fixed = fixed.join(".");
    let (Some(k), Some((_, found, _))) = (key(&fixed), parts(&fixed)) else {
        return unread();
    };
    let numbers: Vec<Number> = found.into_iter().map(Number::of).collect();
    let last = numbers.len() - 1;
    let op = match op {
        "===" | "==" => "=",
        "" if style == "cargo" => "^",
        "" => "=",
        op => op,
    };
    if !style.is_empty() && all.len() < 3 {
        // npm and Cargo read a version cut short as every release it begins.
        let next = after(&numbers, last);
        match op {
            "=" => return Ok(vec![(Op::AtLeast, k), (Op::Below, next)]),
            ">" => return Ok(vec![(Op::AtLeast, next)]),
            "<=" => return Ok(vec![(Op::Below, next)]),
            _ => {}
        }
    }
    let up_to = |k, at| Ok(vec![(Op::AtLeast, k), (Op::Below, after(&numbers, at))]);
    match op {
        "!=" if wild => return unread(),
        "=" | "~" | "~=" | "~>" if wild => return up_to(k, last),
        "^" if wild => return up_to(k, 0),
        "^" => {
            let first = numbers.iter().position(|n| !n.is_zero());
            return up_to(k, first.unwrap_or(last));
        }
        "~" => return up_to(k, last.min(1)),
        "~=" | "~>" => return up_to(k, last.saturating_sub(1)),
        _ => {}
    }
    let op = match op {
        ">=" => Op::AtLeast,
        "<=" => Op::AtMost,
        ">" => Op::Above,
        "<" => Op::Below,
        "!=" => Op::IsNot,
        _ => Op::Is,
    };
    Ok(vec![(op, k)])
}

// Returns: The operator ("" for none) and the text of the term at the start of ``rule``, and what follows it;
//   None when there is no term.
fn term(rule: &str) -> Option<(&str, &str, &str)> {
    let rule = rule.trim_start_matches(is_space);
    let ops = [
        "===", "~=", "~>", "==", ">=", "<=", "!=", "<", ">", "=", "^", "~",
    ];
    let op = ops.into_iter().find(|op| rule.starts_with(op));
    let op = op.unwrap_or_default();
    let rest = rule[op.len()..].trim_start_matches(is_space);
    let ends = |c: char| is_space(c) || ",<>=!~^|".contains(c);
    let end = rest.find(ends).unwrap_or(rest.len());
    if end == 0 {
        return None;
    }
    let after = rest[end..].trim_start_matches(is_space);
    let after = after.strip_prefix(',').unwrap_or(after);
    Some((op, &rest[..end], after))
}

// Returns: The place in ``versions`` of the newest one that ``rule`` allows, None when it allows none. ``style``
//   is whose rules they are where they differ: "cargo", "npm" or "" (Python, Ruby). A trial release counts only
//   when the rule names one, or when there is no other.
// Errors: What is not understood: the text of a term, or "" for the whole rule.
fn newest(versions: &[String], rule: &str, style: &str) -> Result<Option<usize>, String> {
    let each = versions.iter().enumerate();
    let known: Vec<(Key, usize)> = each.filter_map(|(i, v)| Some((key(v)?, i))).collect();
    let (mut allowed, mut trial): (Vec<&(Key, usize)>, bool) = (vec![], false);
    for one in rule.split("||") {
        let one = SPAN.put(strip(one), |m| format!(">={} <={}", m.text(1), m.text(2)));
        let (mut terms, mut rest) = (vec![], one.as_str());
        while !rest.is_empty() {
            let (op, text, more) = term(rest).ok_or_else(String::new)?;
            terms.extend(comparisons(op, text, style)?);
            rest = more;
        }
        trial |= terms.iter().any(|(_, k)| !k.1);
        let fits = |k: &Key| terms.iter().all(|(op, want)| op.holds(k, want));
        allowed.extend(known.iter().filter(|(k, _)| fits(k)));
    }
    if !trial && allowed.iter().any(|x| x.0.1) {
        allowed.retain(|x| x.0.1);
    }
    // (The first one named among those that are the same.)
    let best = allowed
        .into_iter()
        .min_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
    Ok(best.map(|x| x.1))
}

// What harness/checks/version_ranges.py calls.
#[pymodule(name = "version_ranges")]
pub mod part {
    use super::*;

    // Returns: ``version`` as Python compares it, None when it is no version.
    #[pyfunction]
    fn key<'py>(version: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyTuple>>> {
        let py = version.py();
        let Some(Key(numbers, is_final, words)) = super::key(&Halves::of([version])?.1[0]) else {
            return Ok(None);
        };
        let numbers: Vec<_> = numbers
            .iter()
            .map(|n| n.told(py))
            .collect::<PyResult<_>>()?;
        let mut said = vec![];
        for word in words {
            said.push(match word {
                Word::Number(n) => (0, n.told(py)?, String::new()),
                Word::Letters(w) => (1, Number("0".into()).told(py)?, w),
            });
        }
        let numbers = PyTuple::new(py, numbers)?;
        let told = (numbers, is_final, PyTuple::new(py, said)?);
        Ok(Some(told.into_pyobject(py)?))
    }

    // Returns: (where in ``versions`` the newest allowed one is or None, what is not understood or None).
    #[pyfunction]
    fn newest<'py>(
        py: Python<'py>,
        versions: Vec<Bound<'py, PyAny>>,
        rule: Bound<'py, PyAny>,
        style: &str,
    ) -> PyResult<(Option<usize>, Option<Bound<'py, PyAny>>)> {
        let mut texts = versions;
        texts.push(rule);
        let (halves, mut texts) = Halves::many(&texts)?;
        let rule = texts.pop().unwrap_or_default();
        match py.detach(|| super::newest(&texts, &rule, style)) {
            Ok(at) => Ok((at, None)),
            Err(text) => Ok((None, Some(halves.back(py, &text)?))),
        }
    }
}
