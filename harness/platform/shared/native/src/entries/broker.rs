// harness/platform/shared/native/src/entries/broker.rs
// Purpose: What a launch may see and use, decided from its plan before its jail is made: whether a place
//   is inside what it was given, the covers over its hidden, sealed and swapped places, whether a value is
//   a port or one of Haskap's grant tokens, and which hosts its tools reach directly. The broker gathers a
//   launch's facts, asks here, and starts the jail. Names are compared and given back exactly as Python holds
//   them (py::Text), and Python looks at the files: two ways to read one name could let a place through.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/broker.py.

use std::collections::{BTreeSet, HashSet};

use pyo3::prelude::*;

use crate::py::Text;

// Why a rule gave no answer: the launch is refused (what the person is told), or this computer could not
// say what a place is (Python's own error).
#[derive(Debug)]
pub enum Stop {
    Refused(Text),
    Raised(PyErr),
}

// The refusal made of ``pieces``.
macro_rules! refused {
    ($($piece:expr),+) => {{
        let mut why = Text::default();
        $(why.push(&$piece);)+
        Stop::Refused(why)
    }};
}

// A place as Python's pathlib has it: its text; its parts (the root first, "." and doubled separators
// gone); what each part is compared by (on Windows in lower case); whether it is absolute.
#[derive(Clone, Debug, FromPyObject)]
pub struct Place(Text, Vec<Text>, Vec<Text>, bool);

impl Place {
    // Returns: Whether this place is ``root`` or inside it.
    pub fn is_in(&self, root: &Place) -> bool {
        // (Python's ".", without parts, holds what is relative.)
        self.2.starts_with(&root.2) && !(root.2.is_empty() && self.3)
    }

    fn is_under(&self, root: &Place) -> bool {
        root.2.len() < self.2.len() && self.is_in(root)
    }

    fn is_any_of(&self, places: &[Place]) -> bool {
        places.iter().any(|p| self.2 == p.2)
    }

    fn is_in_any_of(&self, places: &[Place]) -> bool {
        places.iter().any(|p| self.is_in(p))
    }

    // Goes on to part ``i`` of ``to``, inside this place.
    fn enter(&mut self, to: &Place, i: usize) {
        let part = &to.1[i];
        if !self.0.ends_with(SEPARATOR) {
            self.0.push(SEPARATOR);
        }
        self.0.push(part);
        self.1.push(part.clone());
        self.2.push(to.2[i].clone());
    }

    fn is_absolute_and_normal(&self) -> bool {
        self.3 && !self.1.iter().any(|part| *part == "..".into())
    }
}

const SEPARATOR: &str = std::path::MAIN_SEPARATOR_STR;

// Returns: Whether ``place`` is one of ``roots`` or inside one.
pub fn within(place: &Place, roots: &[Place]) -> bool {
    place.is_in_any_of(roots)
}

// Checks what the launch of ``name`` reads (``ro``) and writes (``rw``), each where it really is, against
// what it may (``readable``, ``writable``).
// Errors: Refused for the first that is not inside.
pub fn places(
    name: &Text,
    ro: &[Place],
    readable: &[Place],
    rw: &[Place],
    writable: &[Place],
) -> Result<(), Stop> {
    for (asked, given, does) in [(ro, readable, "read"), (rw, writable, "write")] {
        if let Some(p) = asked.iter().find(|p| !p.is_in_any_of(given)) {
            return Err(refused!(name, " may not ", does, " ", p.0));
        }
    }
    Ok(())
}

// A folder or file of this computer (``real``) that a launch sees at ``named``.
pub struct Bind {
    named: Place,
    real: Place,
    writable: bool,
}

// Returns: The binds of a launch, those it reads first. Each is given as (named, real).
pub fn binds(ro: Vec<(Place, Place)>, rw: Vec<(Place, Place)>) -> Vec<Bind> {
    let of = |writable: bool| {
        move |(named, real): (Place, Place)| Bind {
            named,
            real,
            writable,
        }
    };
    ro.into_iter()
        .map(of(false))
        .chain(rw.into_iter().map(of(true)))
        .collect()
}

// Returns: The bind ``place`` is seen through: the deepest; at the same place, the writable one.
// Errors: Refused when it is inside none.
fn seen_through<'b>(place: &Place, binds: &'b [Bind]) -> Result<&'b Bind, Stop> {
    let depth = |b: &Bind| (b.named.1.len(), b.writable);
    binds
        .iter()
        .filter(|b| place.is_under(&b.named))
        .reduce(|best, b| if depth(b) > depth(best) { b } else { best })
        .ok_or_else(|| refused!(place.0, " is not inside what it may use"))
}

// What a place itself is, a link not followed.
#[derive(Clone, Copy, PartialEq)]
pub enum Kind {
    Link,
    Folder,
    File,
    Other,
}

// Tells what is at a place; None when nothing is.
type Look<'l> = &'l dyn Fn(&Text) -> Result<Option<Kind>, Stop>;

// How a place is covered; in the order Python sorts the names of these ("hidden", "sealed", "swapped").
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
enum Cover {
    Hidden,
    Sealed,
    Swapped,
}

// The covers of a launch: the jail arguments that make them, and the folders to make on this computer
// first, in order.
#[derive(Debug, Default)]
pub struct Covers {
    pub args: Vec<Vec<Text>>,
    pub make: Vec<Text>,
}

impl Covers {
    fn arg(&mut self, option: &str, places: &[&Text]) {
        let places = places.iter().map(|p| (*p).clone());
        self.args
            .push(std::iter::once(option.into()).chain(places).collect());
    }
}

// The covers over a launch's ``hidden``, ``sealed`` and ``swapped`` places ((Haskap's copy, the file it is
// seen as)), each inside one of its ``binds``; harness/entries/broker.py (_covers) says what each is.
// ``emptied``: a swapped file is covered by the empty device instead of by its copy.
// ``look`` tells what is on this computer.
// Errors: Refused for a place that cannot be kept as it must be; ``look``'s own.
pub fn covers(
    hidden: Vec<Place>,
    sealed: &[Place],
    swapped: &[(Place, Place)],
    binds: &[Bind],
    emptied: bool,
    look: Look<'_>,
) -> Result<Covers, Stop> {
    let asked = hidden.into_iter().map(|p| (p, Cover::Hidden));
    let asked = asked.chain(sealed.iter().map(|p| (p.clone(), Cover::Sealed)));
    let asked = asked.chain(swapped.iter().map(|(_, p)| (p.clone(), Cover::Swapped)));
    let mut had = HashSet::new();
    let mut items: Vec<(Place, Cover)> = asked
        .filter(|(p, cover)| had.insert((p.2.clone(), *cover)))
        .collect();
    items.sort_by(|(a, x), (b, y)| (a.1.len(), &a.0, x).cmp(&(b.1.len(), &b.0, y)));
    let mut out = Covers::default();
    let (mut rebound, mut done, mut hid, mut made) = (vec![], vec![], vec![], vec![]);
    for (named, cover) in items {
        if !named.is_absolute_and_normal() {
            return Err(refused!("not an absolute, normal path: ", named.0));
        }
        let given = cover == Cover::Swapped;
        if given && named.is_in_any_of(&hid) {
            return Err(refused!(
                named.0,
                ", which Haskap gives as its own copy, is in a hidden folder"
            ));
        }
        if !given && named.is_in_any_of(&done) {
            continue;
        }
        let bind = seen_through(&named, binds)?;
        let (mut host, mut inside, mut writable) =
            (bind.real.clone(), bind.named.clone(), bind.writable);
        let (parts, mut skip) = (named.1.len(), false);
        for i in bind.named.1.len()..parts {
            host.enter(&named, i);
            inside.enter(&named, i);
            let last = i + 1 == parts;
            match look(&host.0)? {
                None if cover != Cover::Hidden && last => {
                    return Err(refused!(named.0, ", which it may only read, is not there"));
                }
                None if given => {
                    return Err(refused!(
                        named.0,
                        ", which Haskap gives as its own copy, is not there"
                    ));
                }
                None if !writable => {
                    skip = true;
                    break;
                }
                None => {
                    if !host.is_any_of(&made) {
                        out.make.push(host.0.clone());
                        made.push(host.clone());
                    }
                }
                // (A sealed path may be one file, as is a swapped one; every other is a folder.)
                Some(kind) => {
                    let fits = match kind {
                        Kind::File => last && cover != Cover::Hidden,
                        Kind::Folder => !(last && given),
                        Kind::Link | Kind::Other => false,
                    };
                    if !fits {
                        return Err(refused!(
                            inside.0,
                            " is a link or not a folder, so Haskap cannot keep ",
                            named.0,
                            " as it must be"
                        ));
                    }
                }
            }
            if given && inside.is_any_of(&done) && !inside.is_any_of(&hid) {
                // (A sealed folder: read-only already, nothing in it bound again writable.)
                writable = false;
            }
            if !last && writable && !inside.is_any_of(&rebound) {
                rebound.push(inside.clone());
                out.arg("--bind", &[&host.0, &inside.0]);
            }
        }
        match cover {
            Cover::Swapped => {
                // (Named twice, the later copy is the one seen.)
                let copy = swapped.iter().rev().find(|(_, dest)| dest.2 == named.2);
                let copy = swap_copy(copy.map_or(&named, |(copy, _)| copy), sealed, binds, look)?;
                let shown = if emptied { "/dev/null".into() } else { copy };
                out.arg("--ro-bind", &[&shown, &named.0]);
            }
            _ if skip => {}
            Cover::Sealed if !writable => {}
            Cover::Sealed => {
                out.arg("--ro-bind", &[&host.0, &named.0]);
                done.push(named);
            }
            Cover::Hidden => {
                out.arg("--tmpfs", &[&named.0]);
                out.arg("--remount-ro", &[&named.0]);
                hid.push(named.clone());
                done.push(named);
            }
        }
    }
    Ok(out)
}

// Returns: Where Haskap's copy ``copy`` of a swapped file is on this computer: a regular file reached
//   through no link, inside one of the launch's ``sealed`` paths, under one of its ``binds``.
// Errors: Refused otherwise; ``look``'s own.
fn swap_copy(copy: &Place, sealed: &[Place], binds: &[Bind], look: Look<'_>) -> Result<Text, Stop> {
    if !copy.is_absolute_and_normal() {
        return Err(refused!("not an absolute, normal path: ", copy.0));
    }
    if !copy.is_in_any_of(sealed) {
        return Err(refused!(
            copy.0,
            ", a copy Haskap gives in a file's place, is not among what it seals"
        ));
    }
    let bind = seen_through(copy, binds)?;
    let (mut host, mut kind) = (bind.real.clone(), Kind::Folder);
    for i in bind.named.1.len()..copy.1.len() {
        host.enter(copy, i);
        kind = look(&host.0)?.ok_or_else(|| {
            refused!(
                copy.0,
                ", a copy Haskap gives in a file's place, is not there"
            )
        })?;
        if kind == Kind::Link {
            return Err(refused!(copy.0, " is reached through a link"));
        }
    }
    if kind != Kind::File {
        return Err(refused!(copy.0, " is not a file"));
    }
    Ok(host.0)
}

// Returns: Whether ``value`` is a port of ``low`` or above that is not one of ``taken``.
pub fn is_port(value: i64, low: u16, taken: &[u16]) -> bool {
    u16::try_from(value).is_ok_and(|port| port >= low && !taken.contains(&port))
}

// Returns: Whether ``value`` is exactly one of Haskap's grant tokens (harness.runtime.proxy.ProxyState.mint):
//   "hx-" and 32 url-safe characters.
pub fn is_grant_token(value: &str) -> bool {
    value.strip_prefix("hx-").is_some_and(|rest| {
        rest.len() == 32
            && rest
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    })
}

// Returns: The variables ``proxies`` (NO_PROXY's names and values) with ``hosts`` added, but not those of
//   ``own``, which the agent's own client reaches itself; where one is, also the whole list for its tools,
//   under ``prefix`` and the variable's name.
pub fn stood_in_directly(
    proxies: Vec<(Text, Text)>,
    mut hosts: Vec<Text>,
    own: &BTreeSet<Text>,
    prefix: &Text,
) -> Vec<(Text, Text)> {
    hosts.sort();
    let mut others = hosts.clone();
    others.dedup();
    others.retain(|h| !own.contains(h));
    let mut out = Vec::new();
    for (name, value) in proxies {
        let with = |more: &[Text]| {
            let mut said = value.clone();
            for host in more {
                said.push(",");
                said.push(host);
            }
            said
        };
        out.push((name.clone(), with(&others)));
        if hosts.iter().any(|h| own.contains(h)) {
            let mut tools = prefix.clone();
            tools.push(&name);
            out.push((tools, with(&hosts)));
        }
    }
    out
}

#[cfg(all(test, unix))]
mod tests {
    use std::fs;
    use std::os::unix::fs::symlink;
    use std::path::{Path, PathBuf};

    use super::*;

    // Returns: ``path`` as the broker gives it, its ".." kept.
    fn place(path: impl AsRef<Path>) -> Place {
        let path = path.as_ref();
        let parts: Vec<Text> = path.iter().map(|p| p.to_str().unwrap().into()).collect();
        let text = path.to_str().unwrap().into();
        Place(text, parts.clone(), parts, path.is_absolute())
    }

    // Tells what is at ``path``, as Python's lstat does.
    fn look(path: &Text) -> Result<Option<Kind>, Stop> {
        Ok(Path::new(path.sound()).symlink_metadata().ok().map(|m| {
            match (m.is_symlink(), m.is_dir(), m.is_file()) {
                (true, ..) => Kind::Link,
                (_, true, _) => Kind::Folder,
                (.., true) => Kind::File,
                _ => Kind::Other,
            }
        }))
    }

    // Returns: A folder of the test's own, empty.
    fn room(name: &str) -> PathBuf {
        let made =
            std::env::temp_dir().join(format!("haskap-broker-{}-{name}", std::process::id()));
        let _ = fs::remove_dir_all(&made);
        fs::create_dir_all(&made).unwrap();
        made.canonicalize().unwrap()
    }

    fn whole(root: &Path, writable: bool) -> Vec<Bind> {
        let both = vec![(place(root), place(root))];
        if writable {
            binds(vec![], both)
        } else {
            binds(both, vec![])
        }
    }

    fn args(got: &Covers) -> Vec<String> {
        let line = |a: &Vec<Text>| a.iter().map(Text::sound).collect::<Vec<_>>().join(" ");
        got.args.iter().map(line).collect()
    }

    fn why(got: Result<Covers, Stop>) -> String {
        match got {
            Err(Stop::Refused(why)) => why.sound().to_owned(),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn a_place_is_inside_only_by_whole_names() {
        let roots = [place("/run/a"), place("/x")];
        for inside in ["/run/a", "/run/a/b", "/x/y/z"] {
            assert!(within(&place(inside), &roots), "{inside}");
        }
        for outside in ["/run/ab", "/run", "/", "run/a"] {
            assert!(!within(&place(outside), &roots), "{outside}");
        }
        assert!(within(&place("/any"), &[place("/")]));
        assert!(!within(&place("/any"), &[place("")]));
        // (The root "//" is not "/".)
        let parts = vec!["//".into(), "x".into(), "y".into()];
        let double = Place("//x/y".into(), parts.clone(), parts, true);
        assert!(!within(&double, &roots));
    }

    #[test]
    fn a_hidden_folder_is_covered_and_the_way_to_it_cannot_be_moved() {
        let root = room("hidden");
        fs::create_dir_all(root.join("a/b")).unwrap();
        let r = root.display();
        let got = covers(
            vec![place(root.join("a/b/c"))],
            &[],
            &[],
            &whole(&root, true),
            false,
            &look,
        )
        .unwrap();
        assert_eq!(
            args(&got),
            [
                format!("--bind {r}/a {r}/a"),
                format!("--bind {r}/a/b {r}/a/b"),
                format!("--tmpfs {r}/a/b/c"),
                format!("--remount-ro {r}/a/b/c"),
            ]
        );
        assert_eq!(got.make, [place(root.join("a/b/c")).0]);
        // Where nothing can be written, one that is not there is left as it is.
        let got = covers(
            vec![place(root.join("a/b/c"))],
            &[],
            &[],
            &whole(&root, false),
            false,
            &look,
        )
        .unwrap();
        assert!(got.args.is_empty() && got.make.is_empty());
    }

    #[test]
    fn nothing_is_covered_through_a_link_or_outside_what_is_given() {
        let root = room("links");
        fs::create_dir(root.join("real")).unwrap();
        symlink(root.join("real"), root.join("link")).unwrap();
        let hide = |p: PathBuf| covers(vec![place(p)], &[], &[], &whole(&root, true), false, &look);
        assert!(why(hide(root.join("link/x"))).contains("is a link or not a folder"));
        assert!(why(hide(root.clone())).ends_with("is not inside what it may use"));
        assert!(why(hide("/elsewhere".into())).ends_with("is not inside what it may use"));
        let up = place(root.join("real/../real"));
        assert!(
            why(covers(
                vec![up],
                &[],
                &[],
                &whole(&root, true),
                false,
                &look
            ))
            .starts_with("not an absolute, normal path")
        );
    }

    #[test]
    fn a_swapped_file_shows_haskaps_copy_which_must_be_sealed() {
        let root = room("swapped");
        fs::create_dir(root.join("own")).unwrap();
        for file in ["own/copy", "seen"] {
            fs::write(root.join(file), "").unwrap();
        }
        let swap = [(place(root.join("own/copy")), place(root.join("seen")))];
        let sealed = [place(root.join("own"))];
        let given = |sealed: &[Place], emptied| {
            covers(vec![], sealed, &swap, &whole(&root, true), emptied, &look)
        };
        let r = root.display();
        assert_eq!(
            args(&given(&sealed, false).unwrap())[1],
            format!("--ro-bind {r}/own/copy {r}/seen")
        );
        assert_eq!(
            args(&given(&sealed, true).unwrap())[1],
            format!("--ro-bind /dev/null {r}/seen")
        );
        assert!(why(given(&[], false)).ends_with("is not among what it seals"));
    }

    #[test]
    fn ports_and_grant_tokens_are_exact() {
        assert!(is_port(1024, 1024, &[]) && is_port(65535, 1, &[53]));
        assert!(!is_port(1023, 1024, &[]) && !is_port(65536, 1, &[]) && !is_port(-1, 1, &[]));
        assert!(!is_port(53, 1, &[53]));
        let token = format!("hx-{}", "aZ0_-".repeat(6) + "xy");
        assert!(is_grant_token(&token));
        for not in [
            format!("{token}x"),
            format!("{token}\n"),
            token[..34].into(),
            token.replace("hx-", "sk-"),
        ] {
            assert!(!is_grant_token(&not), "{not:?}");
        }
    }
}
