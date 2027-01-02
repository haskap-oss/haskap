// harness/platform/shared/native/src/entries/git_sides.rs
// Purpose: Git's own files in a project that changed here while a run worked on a copy of it on another machine, where the run
//   changed them too. Each of them alone is no thing to keep: the index (.git/index) says what the next commit is made of,
//   and that is counted from the commit the project is at. So
//   * where the commit is the one of before here (a status wrote the index anew, or something was staged), the run's index goes
//     with the run's commit, and what was staged here is staged in it again;
//   * where something here made a commit, or went to another, what says so stays together: HEAD, its log and the index;
//   * a commit of the run that no branch leads to then has a name of its own (KEPT), so that it is found, and Git keeps it.
//   Nothing is asked of git itself: a run can write what it obeys in such a folder.
// Used by: harness/platform/shared/native/src/entries/places.rs (note_git, meanwhile).

use std::collections::{BTreeMap, BTreeSet};
use std::io::Read;

use crate::disk::{bytes_of, path_of};
use crate::hash;
use crate::walk::{Folder, Kind};

// The largest of these files that is read, and how deep the names of branches go at the most.
const MOST: u64 = 256 << 20;
const DEEP: usize = 24;
// Where the run's commits that no branch leads to are named.
const KEPT: &str = "refs/haskap/";

// What an index holds, by path and stage: what git tells one from another by (the kind of file, its content, its flags), and
// the entry as it stands there.
type Entries = BTreeMap<(Vec<u8>, u8), (Vec<u8>, Vec<u8>)>;

// What one of Git's folders of a working copy says, at one moment.
#[derive(Default)]
pub struct State {
    // HEAD as it is written; and the commit it leads to, "" where that cannot be told.
    head: (Vec<u8>, Vec<u8>),
    // The commit of each branch, tag and the like by its name, and the names of those that have a file of their own.
    refs: BTreeMap<Vec<u8>, Vec<u8>>,
    loose: BTreeSet<Vec<u8>>,
    // None where the index cannot be read.
    index: Option<Index>,
}

struct Index {
    entries: Entries,
    version: u32,
    // Whether it is summed with SHA-1.
    is_short: bool,
}

impl Index {
    // Returns: What tells what is staged from anything else that could be.
    fn digest(&self) -> String {
        let mut said = Vec::new();
        for ((path, stage), (is, _)) in &self.entries {
            said.extend([&path[..], &[0, *stage], is].concat());
        }
        hash::hex(&hash::sha256(&said))
    }

    fn of(data: &[u8]) -> Option<Index> {
        let is_none = |sum: &[u8]| sum.iter().all(|b| *b == 0);
        let (is_short, end) = [(true, 20), (false, 32)]
            .into_iter()
            .find_map(|(short, sum)| {
                let end = data.len().checked_sub(sum)?;
                let is = if short {
                    is_none(&data[end..])
                        || sha1_smol::Sha1::from(&data[..end]).digest().bytes() == data[end..]
                } else {
                    hash::sha256(&data[..end]) == data[end..]
                };
                is.then_some((short, end))
            })?;
        let number = |at: usize| Some(u32::from_be_bytes(data.get(at..at + 4)?.try_into().ok()?));
        let (version, count) = (number(4)?, number(8)?);
        if !data.starts_with(b"DIRC") || !(2..=4).contains(&version) {
            return None;
        }
        let sum = if is_short { 20 } else { 32 };
        let (mut at, mut path, mut entries) = (12, Vec::new(), Entries::new());
        for _ in 0..count {
            let flags = data.get(at + 40 + sum..at + 42 + sum)?;
            let long = if flags[0] & 0x40 != 0 { 2 } else { 0 };
            let mut name = at + 42 + sum + long;
            let more = data.get(at + 42 + sum..name)?;
            if version == 4 {
                let (mut less, mut n) = ((*data.get(name)? & 0x7f) as usize, name);
                while data.get(n)? & 0x80 != 0 {
                    n += 1;
                    less = less.checked_add(1)?.checked_mul(128)? + (data.get(n)? & 0x7f) as usize;
                }
                path.truncate(path.len().checked_sub(less)?);
                name = n + 1;
            } else {
                path.clear();
            }
            let n = memchr::memchr(0, data.get(name..end)?)?;
            path.extend_from_slice(&data[name..name + n]);
            let is = [
                &data[at + 24..at + 28],
                &data[at + 40..at + 40 + sum],
                &[flags[0] & 0x80],
                more,
            ];
            // (As it stands there, but for its path, which is not written in whole in version 4.)
            let whole = data[at..at + 42 + sum + long].to_vec();
            let stage = (flags[0] >> 4) & 3;
            entries.insert((path.clone(), stage), (is.concat(), whole));
            at = if version == 4 {
                name + n + 1
            } else {
                at + ((name + n - at) / 8 + 1) * 8
            };
        }
        // (What it shares with another file is not in it.)
        while let Some(called) = data.get(at..at + 4).filter(|_| at + 8 <= end) {
            if called == b"link" {
                return None;
            }
            at = at.checked_add(8 + number(at + 4)? as usize)?;
        }
        Some(Index {
            version,
            entries,
            is_short,
        })
    }

    // Returns: It as a file, without what Git only keeps in it to be quick; None for one this does not write.
    fn file(&self) -> Option<Vec<u8>> {
        if !self.is_short || self.version == 4 {
            return None;
        }
        let count = u32::try_from(self.entries.len()).ok()?;
        let is_long = self.entries.values().any(|(_, whole)| whole.len() > 62);
        let version: u32 = if is_long { 3 } else { 2 };
        let mut out = [&b"DIRC"[..], &version.to_be_bytes(), &count.to_be_bytes()].concat();
        for ((path, _), (_, whole)) in &self.entries {
            let long = whole.len() + path.len();
            out.extend([&whole[..], path, &[0; 8][..8 - long % 8]].concat());
        }
        let sum = sha1_smol::Sha1::from(&out).digest().bytes();
        out.extend(sum);
        Some(out)
    }
}

// Returns: The file ``rel`` of ``root``, read through no link; None for none.
fn read(root: &Folder, rel: &[u8]) -> Option<Vec<u8>> {
    let rel = path_of(rel);
    let (at, name) = root.way(&rel).ok()?;
    let is = at.about(name).ok()?;
    if is.kind != Kind::File {
        return None;
    }
    let (mut data, mut file) = (Vec::new(), at.file(name).ok()?);
    Read::take(&mut file, MOST + 1)
        .read_to_end(&mut data)
        .ok()?;
    (data.len() as u64 <= MOST).then_some(data)
}

fn trimmed(text: &[u8]) -> Vec<u8> {
    text.trim_ascii().to_vec()
}

// Returns: Whether ``text`` is a commit's name.
fn is_commit(text: &[u8]) -> bool {
    matches!(text.len(), 40 | 64) && text.iter().all(u8::is_ascii_hexdigit)
}

// Returns: Whether ``name`` is one that Git gives to a branch, a tag and the like (git check-ref-format), which is then the
//   way to its file: a run writes them as it likes.
fn is_ref(name: &[u8]) -> bool {
    let is_part =
        |part: &[u8]| !part.is_empty() && !part.starts_with(b".") && !part.ends_with(b".lock");
    let is_sign = |b: &u8| *b > b' ' && *b != 0x7f && !b"~^:?*[\\".contains(b);
    name.starts_with(b"refs/")
        && name.split(|b| *b == b'/').all(is_part)
        && name.iter().all(is_sign)
        && !name.ends_with(b".")
        && !name.windows(2).any(|two| two == b".." || two == b"@{")
}

// Returns: The folder that Git's folder ``of`` of one working copy shares with the others of its project.
fn common(of: &[u8]) -> &[u8] {
    let mut parts = of.rsplitn(3, |b| *b == b'/');
    match (parts.next(), parts.next(), parts.next()) {
        (Some(_), Some(b"worktrees"), Some(above)) => above,
        _ => of,
    }
}

// Returns: What Git's folder ``of`` in ``root`` says.
pub fn state(root: &Folder, of: &[u8]) -> State {
    let (shared, mut out) = (common(of), State::default());
    let at = |folder: &[u8], rel: &[u8]| [folder, b"/", rel].concat();
    for line in read(root, &at(shared, b"packed-refs"))
        .unwrap_or_default()
        .split(|b| *b == b'\n')
    {
        let mut words = line.splitn(2, |b| *b == b' ');
        if let (Some(is), Some(name)) = (words.next(), words.next())
            && is_commit(is)
            && is_ref(name.trim_ascii_end())
        {
            out.refs.insert(name.trim_ascii_end().into(), is.into());
        }
    }
    let mut waiting = vec![(b"refs".to_vec(), 0)];
    while let Some((folder, deep)) = waiting.pop() {
        let listed = root
            .at(&path_of(&at(shared, &folder)))
            .and_then(|folder| folder.list());
        for (name, kind) in listed.unwrap_or_default() {
            let name = at(&folder, &bytes_of(&name));
            if kind == Kind::Folder && deep < DEEP {
                waiting.push((name, deep + 1));
            } else if kind == Kind::File
                && let Some(is) = read(root, &at(shared, &name)).map(|is| trimmed(&is))
                && is_commit(&is)
                && is_ref(&name)
            {
                out.loose.insert(name.clone());
                out.refs.insert(name, is);
            }
        }
    }
    let head = trimmed(&read(root, &at(of, b"HEAD")).unwrap_or_default());
    let leads = match head.strip_prefix(b"ref:").map(trimmed) {
        Some(branch) => out.refs.get(&branch).cloned().unwrap_or_default(),
        None => head.clone(),
    };
    // (Git can keep all of them in files of another kind: this says whether any changed.)
    let tables = read(root, &at(shared, b"reftable/tables.list")).unwrap_or_default();
    out.head = (head, [leads, tables].concat());
    out.index = read(root, &at(of, b"index")).and_then(|data| Index::of(&data));
    out
}

// Returns: Git's folders among the files ``names`` of a tree: each has an index, and a HEAD beside it.
pub fn folders<'a>(names: impl Iterator<Item = &'a Vec<u8>>) -> Vec<Vec<u8>> {
    let (mut with, mut heads) = (Vec::new(), BTreeSet::new());
    for name in names {
        if let Some(of) = name.strip_suffix(b"/index") {
            with.push(of.to_vec());
        } else if let Some(of) = name.strip_suffix(b"/HEAD") {
            heads.insert(of);
        }
    }
    with.retain(|of| heads.contains(&of[..]));
    with
}

// Returns: ``all`` (Git's folders, and what each says) as one file, which told reads.
pub fn said(all: &[(Vec<u8>, State)]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut add = |words: &[&[u8]]| {
        for word in words {
            out.extend((word.len() as u64).to_be_bytes());
            out.extend(*word);
        }
    };
    for (of, is) in all {
        add(&[b"G", of, &is.head.0, &is.head.1]);
        for (name, commit) in &is.refs {
            add(&[b"R", name, commit]);
        }
        if let Some(index) = &is.index {
            add(&[b"I"]);
            for ((path, stage), (its, _)) in &index.entries {
                add(&[b"E", path, &[*stage], its]);
            }
        }
    }
    out
}

// What an index says of each of its paths, by the path and its stage.
type Staged = BTreeMap<(Vec<u8>, u8), Vec<u8>>;

// What a folder of Git's said as the run's copy of it was sent: HEAD and the commit it led to, the others, what was staged.
#[derive(Default)]
struct Sent {
    head: (Vec<u8>, Vec<u8>),
    refs: BTreeMap<Vec<u8>, Vec<u8>>,
    staged: Option<Staged>,
}

fn told(text: &[u8]) -> BTreeMap<Vec<u8>, Sent> {
    let (mut out, mut of, mut rest) = (BTreeMap::new(), Vec::new(), text);
    let mut next = || {
        let (long, more) = rest.split_first_chunk::<8>()?;
        let (word, more) = more.split_at_checked(u64::from_be_bytes(*long) as usize)?;
        rest = more;
        Some(word.to_vec())
    };
    while let Some(what) = next() {
        let is: &mut Sent = match &what[..] {
            b"G" => {
                of = next().unwrap_or_default();
                out.entry(of.clone()).or_default()
            }
            _ => out.entry(of.clone()).or_default(),
        };
        let mut word = || next().unwrap_or_default();
        match &what[..] {
            b"G" => is.head = (word(), word()),
            b"R" => drop(is.refs.insert(word(), word())),
            b"I" => is.staged = Some(BTreeMap::new()),
            _ => {
                let (path, stage, its) = (word(), word(), word());
                let stage = stage.first().copied().unwrap_or_default();
                is.staged.get_or_insert_default().insert((path, stage), its);
            }
        }
    }
    out
}

// What becomes of Git's files that changed on both sides.
#[derive(Default)]
pub struct Sides {
    // Of those that stay here: which come from the run all the same, each with the digest of what is staged here now.
    pub theirs: Vec<(Vec<u8>, String)>,
    // Those that stay here with them.
    pub mine: Vec<Vec<u8>>,
    // The files that are made in the copy that came back.
    pub made: Vec<(Vec<u8>, Vec<u8>)>,
    // For the person: ("commits" or "unstaged", a name; or "index", one of Git's folders).
    pub said: Vec<(&'static str, Vec<u8>)>,
}

// What is known of the copy that came back, before what the run did not change is taken out of it.
pub struct Came(Vec<(Vec<u8>, Sent, State)>);

// Returns: What Git's folders say in the copy ``got`` that was ``sent`` (a file of said's), of those in which something
//   ``changed`` here.
pub fn came(sent: &[u8], got: &Folder, changed: &BTreeSet<&[u8]>) -> Came {
    let is_in = |of: &Vec<u8>| {
        let start = [common(of), b"/"].concat();
        let first = changed.range(&start[..]..).next();
        first.is_some_and(|name| name.starts_with(&start))
    };
    let all = told(sent).into_iter().filter(|(of, _)| is_in(of));
    Came(
        all.map(|(of, sent)| (of.clone(), sent, state(got, &of)))
            .collect(),
    )
}

// Returns: What becomes of Git's files, where those called ``mine`` stay in ``here``. ``is_there``: whether the copy has a file.
pub fn sides(
    came: Came,
    here: &Folder,
    mine: &[Vec<u8>],
    is_there: &dyn Fn(&[u8]) -> bool,
) -> Sides {
    let (mut out, stay) = (Sides::default(), mine.iter().collect::<BTreeSet<_>>());
    for (of, sent, theirs) in came.0 {
        let (ours, shared) = (state(here, &of), common(&of));
        let at = |folder: &[u8], rel: &[u8]| [folder, b"/", rel].concat();
        let (index, head) = (at(&of, b"index"), at(&of, b"HEAD"));
        let (we, they) = (ours.head != sent.head, theirs.head != sent.head);
        let is_both = stay.contains(&index) && is_there(&index);
        let mut heads_stay = stay.contains(&head);
        if we && they && !heads_stay && is_there(&head) {
            heads_stay = true;
            out.mine.extend(
                [head, at(&of, b"logs/HEAD")]
                    .into_iter()
                    .filter(|it| is_there(it)),
            );
        }
        let is_read = sent.staged.is_some() && ours.index.is_some() && theirs.index.is_some();
        if is_both && !we && they && !is_read {
            out.said.push(("index", of.clone()));
        }
        if let (true, false, Some(staged), Some(now)) = (is_both, we, &sent.staged, &ours.index) {
            let mut changed: BTreeSet<&(Vec<u8>, u8)> = staged.keys().collect();
            changed.extend(now.entries.keys());
            changed.retain(|it| staged.get(*it) != now.entries.get(*it).map(|(is, _)| is));
            if let Some(mut index_there) = theirs.index
                && (they || changed.is_empty())
            {
                let paths: BTreeSet<&Vec<u8>> = changed.iter().map(|(path, _)| path).collect();
                let of_path = |path: &Vec<u8>| (path.clone(), 0)..=(path.clone(), 3);
                let (mut again, mut lost) = (false, Vec::new());
                let is_one_kind = index_there.is_short && now.is_short;
                for path in paths {
                    let was = staged.range(of_path(path));
                    let there = index_there.entries.range(of_path(path));
                    let is_as_sent = was.eq(there.map(|(at, (is, _))| (at, is)));
                    if !is_as_sent || !is_one_kind || index_there.version == 4 {
                        lost.push(path.clone());
                        continue;
                    }
                    index_there.entries.retain(|(at, _), _| at != path);
                    let its = now.entries.range(of_path(path));
                    index_there
                        .entries
                        .extend(its.map(|(at, is)| (at.clone(), is.clone())));
                    again = true;
                }
                if again && let Some(data) = index_there.file() {
                    out.made.push((index.clone(), data));
                }
                out.said
                    .extend(lost.into_iter().map(|path| ("unstaged", path)));
                out.theirs.push((index, now.digest()));
            }
        }
        // (Worktrees of one project have the same branches: once.)
        let mut names = BTreeMap::new();
        for (name, is) in &theirs.refs {
            let (was, mine) = (sent.refs.get(name), ours.refs.get(name));
            if was == Some(is) || mine == Some(is) || name.starts_with(KEPT.as_bytes()) {
                continue;
            }
            if was == mine {
                let file = at(shared, name);
                if !theirs.loose.contains(name) && stay.contains(&at(shared, b"packed-refs")) {
                    out.made.push((file, [&is[..], b"\n"].concat()));
                }
            } else if mine.is_some() {
                names.insert(
                    is.clone(),
                    name.strip_prefix(b"refs/heads/").unwrap_or(name).to_vec(),
                );
            }
        }
        let (_, commit) = &theirs.head;
        if heads_stay
            && is_commit(commit)
            && theirs.head.0 == *commit
            && *commit != sent.head.1
            && *commit != ours.head.1
            && !theirs.refs.values().any(|is| is == commit)
        {
            names.insert(commit.clone(), b"HEAD".to_vec());
        }
        for (commit, name) in names {
            let name = [KEPT.as_bytes(), &name, b"-", &commit[..8]].concat();
            let file = at(shared, &name);
            if !out.made.iter().any(|(had, _)| *had == file) {
                out.made.push((file, [&commit[..], b"\n"].concat()));
                out.said.push(("commits", name));
            }
        }
    }
    out
}

// Returns: Whether what is staged in the index ``name`` of folder ``at`` still has the digest ``is`` (Sides.theirs).
pub fn is_staged_as(at: &Folder, name: &[u8], is: &str) -> bool {
    let index = read(at, name).and_then(|data| Index::of(&data));
    index.is_some_and(|index| index.digest() == is)
}
