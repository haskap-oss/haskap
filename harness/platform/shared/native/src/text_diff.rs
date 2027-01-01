// harness/platform/shared/native/src/text_diff.rs
// Purpose: What differs between two texts, line by line, as Python's difflib has it: the lines both have, matched as its
//   SequenceMatcher matches them, and its unified_diff. A file whose every row was changed is compared at once, where
//   Python goes over the whole of it again for each row.
// Used by: entries/file_watch.rs, lib.rs (harness/haskap_agents/activity.py, harness/custom_entries/store.py).

use std::collections::HashMap;
use std::ops::Range;

use pyo3::prelude::*;

use crate::chars;
use crate::py::Text;
use crate::record::private_key;

// Where a run of lines that both have begins in each, and how long it is.
pub type Block = (usize, usize, usize);

// Returns: The runs of lines that ``a`` and ``b`` both have, in order (SequenceMatcher.get_matching_blocks, without its
//   last, empty one): the longest run that both have, then again on either side of it; a line that is more than a
//   hundredth of a ``b`` of 200 lines or more begins no run.
pub fn blocks(a: &[u64], b: &[u64]) -> Vec<Block> {
    if a == b {
        return if a.is_empty() {
            Vec::new()
        } else {
            vec![(0, 0, a.len())]
        };
    }
    // Where each line is in ``b``.
    let mut places: HashMap<u64, Vec<usize>> = HashMap::new();
    for (j, line) in b.iter().enumerate() {
        places.entry(*line).or_default().push(j);
    }
    if b.len() >= 200 {
        places.retain(|_, at| at.len() <= b.len() / 100 + 1);
    }
    let places: Vec<&[usize]> = a
        .iter()
        .map(|line| places.get(line).map_or(&[][..], Vec::as_slice))
        .collect();
    // How long the run is that ends with the line of ``a`` before and line j - 1 of ``b``, and with this one and line j.
    let mut rows = [vec![0; b.len() + 1], vec![0; b.len() + 1]];
    // (Each with the longest a run in it can be: no part of what was gone over has a longer one than the whole had.)
    let (mut out, mut todo) = (Vec::new(), vec![(0..a.len(), 0..b.len(), usize::MAX)]);
    while let Some((of_a, of_b, most)) = todo.pop() {
        let (mut i, mut j, mut n) = longest(&places, &of_a, &of_b, most, &mut rows);
        let most = n;
        while i > of_a.start && j > of_b.start && a[i - 1] == b[j - 1] {
            (i, j, n) = (i - 1, j - 1, n + 1);
        }
        while i + n < of_a.end && j + n < of_b.end && a[i + n] == b[j + n] {
            n += 1;
        }
        if n == 0 {
            continue;
        }
        out.push((i, j, n));
        if of_a.start < i && of_b.start < j {
            todo.push((of_a.start..i, of_b.start..j, most));
        }
        if i + n < of_a.end && j + n < of_b.end {
            todo.push((i + n..of_a.end, j + n..of_b.end, most));
        }
    }
    out.sort_unstable();
    // (Those that touch are one.)
    out.dedup_by(|next, last| {
        let touch = last.0 + last.2 == next.0 && last.1 + last.2 == next.1;
        if touch {
            last.2 += next.2;
        }
        touch
    });
    out
}

// Returns: The first of the longest runs in ``of_a`` and ``of_b``, none being longer than ``most``; ``places``: where in
//   ``b`` each line of ``a`` is; ``rows``: two rows of zeros, which they are again after it.
fn longest(
    places: &[&[usize]],
    of_a: &Range<usize>,
    of_b: &Range<usize>,
    most: usize,
    [last, now]: &mut [Vec<usize>; 2],
) -> Block {
    let (mut i, mut j, mut n) = (of_a.start, of_b.start, 0);
    let mut before: &[usize] = &[];
    for at in of_a.clone() {
        let all = places[at];
        let all = &all[all.partition_point(|p| *p < of_b.start)..];
        let all = &all[..all.partition_point(|p| *p < of_b.end)];
        for &p in all {
            let run = last[p] + 1;
            now[p + 1] = run;
            if run > n {
                (i, j, n) = (at + 1 - run, p + 1 - run, run);
                if n == most {
                    break;
                }
            }
        }
        for &p in before {
            last[p + 1] = 0;
        }
        std::mem::swap(last, now);
        before = all;
        if n == most {
            break;
        }
    }
    for &p in before {
        last[p + 1] = 0;
    }
    (i, j, n)
}

// A part of both texts: the same in both, or not (either may be empty then).
#[derive(Clone)]
struct Part {
    is_same: bool,
    a: Range<usize>,
    b: Range<usize>,
}

// Returns: The parts of the texts, one after another (SequenceMatcher.get_opcodes).
fn parts(a: &[u64], b: &[u64]) -> Vec<Part> {
    let (mut out, mut i, mut j) = (Vec::new(), 0, 0);
    let end = (a.len(), b.len(), 0);
    for (x, y, n) in blocks(a, b).into_iter().chain([end]) {
        let mut add = |is_same, a: Range<usize>, b: Range<usize>| {
            if !(a.is_empty() && b.is_empty()) {
                out.push(Part { is_same, a, b });
            }
        };
        add(false, i..x, j..y);
        add(true, x..x + n, y..y + n);
        (i, j) = (x + n, y + n);
    }
    out
}

// Returns: ``range`` of lines as a hunk's header names it.
fn named(range: Range<usize>) -> String {
    match range.len() {
        1 => (range.start + 1).to_string(),
        0 => format!("{},0", range.start),
        n => format!("{},{n}", range.start + 1),
    }
}

// Returns: The lines of the unified diff of ``a`` and ``b``, called ``from`` and ``to``, with ``around`` lines around each
//   change (difflib.unified_diff with no line ends); none when both are the same. ``hidden``: which lines of ``a`` and of ``b``
//   are a private key's, whose place alone is shown.
pub fn unified(
    a: &[u8],
    b: &[u8],
    from: &Text,
    to: &Text,
    around: usize,
    hidden: &[Vec<bool>; 2],
) -> Vec<Text> {
    let (a, b): (Vec<_>, Vec<_>) = (chars::lines(a).collect(), chars::lines(b).collect());
    let mut numbers: HashMap<&[u8], u64> = HashMap::new();
    for line in a.iter().chain(&b) {
        let next = numbers.len() as u64;
        numbers.entry(line).or_insert(next);
    }
    let numbered = |of: &[&[u8]]| -> Vec<u64> { of.iter().map(|line| numbers[line]).collect() };
    let mut parts = parts(&numbered(&a), &numbered(&b));
    // (Only the lines nearest to a change are shown of what is the same.)
    let first = |p: &Part| Part {
        a: p.a.start..p.a.end.min(p.a.start + around),
        b: p.b.start..p.b.end.min(p.b.start + around),
        ..*p
    };
    let last = |p: &Part| Part {
        a: p.a.start.max(p.a.end.saturating_sub(around))..p.a.end,
        b: p.b.start.max(p.b.end.saturating_sub(around))..p.b.end,
        ..*p
    };
    if let Some(p) = parts.first_mut().filter(|p| p.is_same) {
        *p = last(p);
    }
    if let Some(p) = parts.last_mut().filter(|p| p.is_same) {
        *p = first(p);
    }
    let (mut hunks, mut hunk) = (Vec::new(), Vec::new());
    for part in parts {
        if part.is_same && part.a.len() > 2 * around {
            hunk.push(first(&part));
            hunks.push(std::mem::replace(&mut hunk, vec![last(&part)]));
        } else {
            hunk.push(part);
        }
    }
    hunks.push(hunk);
    hunks.retain(|hunk| hunk.iter().any(|p| !p.is_same));
    let mut out = Vec::new();
    if hunks.is_empty() {
        return out;
    }
    let line = |mark: &str, line: &[u8]| {
        let mut out = Text::from(mark);
        out.push(line);
        out
    };
    out.push(line("--- ", from.as_ref()));
    out.push(line("+++ ", to.as_ref()));
    for hunk in hunks {
        let (Some(first), Some(last)) = (hunk.first(), hunk.last()) else {
            continue;
        };
        let was = named(first.a.start..last.a.end);
        let is = named(first.b.start..last.b.end);
        out.push(format!("@@ -{was} +{is} @@").into());
        for p in hunk {
            let mark = if p.is_same { " " } else { "-" };
            let mut put = |mark, of: &[&[u8]], lines: Range<usize>, hidden: &[bool]| {
                out.extend(lines.map(|i| match hidden.get(i) {
                    Some(true) => line(mark, private_key::MARK.as_bytes()),
                    _ => line(mark, of[i]),
                }));
            };
            put(mark, &a, p.a, &hidden[0]);
            if !p.is_same {
                put("+", &b, p.b, &hidden[1]);
            }
        }
    }
    out
}

#[pymodule(name = "text_diff")]
pub mod part {
    use super::*;

    // Returns: The lines of the unified diff of texts ``a`` and ``b``, called ``from`` and ``to``, with ``around`` lines
    //   around each change; [] when their lines are the same.
    #[pyfunction]
    fn unified(py: Python<'_>, a: Text, b: Text, from: Text, to: Text, around: usize) -> Vec<Text> {
        py.detach(|| {
            super::unified(
                a.as_ref(),
                b.as_ref(),
                &from,
                &to,
                around,
                &Default::default(),
            )
        })
    }

    // Returns: blocks', of two lists of lines, a number for each.
    #[pyfunction]
    fn blocks(py: Python<'_>, a: Vec<u64>, b: Vec<u64>) -> Vec<Block> {
        py.detach(|| super::blocks(&a, &b))
    }
}
