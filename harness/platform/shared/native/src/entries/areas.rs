// harness/platform/shared/native/src/entries/areas.rs
// Purpose: What a licence is, by Debian's model (Debian Policy ch. 2,
//   https://www.debian.org/doc/debian-policy/ch-archive.html, and the Debian Free Software Guidelines,
//   https://www.debian.org/social_contract): a written list of free licences decides, never the entry. Reads an
//   SPDX licence expression and says whether it is free, what it allows, and how people know it. Which area of
//   the catalog an entry is in is harness/entries/areas.py's.
// Used by: entries/manifest_checks.rs, harness/entries/areas.py.

use crate::py::is_space;

// The free licences, by SPDX id: each is an open-source licence (OSI) that also meets the DFSG. Every licence
// the catalog uses is here, with the common others. A licence not on this list is non-free until it is added
// here by hand, after reading it.
pub const PERMISSIVE: [&str; 18] = [
    "MIT",
    "MIT-0",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "Zlib",
    "0BSD",
    "Unlicense",
    "BSL-1.0",
    "PSF-2.0",
    "Python-2.0",
    "CC0-1.0",
    "CC-BY-4.0",
    "Artistic-2.0",
    "X11",
    "NCSA",
    "UPL-1.0",
];
pub const COPYLEFT: [&str; 20] = [
    "GPL-2.0",
    "GPL-2.0-only",
    "GPL-2.0-or-later",
    "GPL-3.0",
    "GPL-3.0-only",
    "GPL-3.0-or-later",
    "LGPL-2.1",
    "LGPL-2.1-only",
    "LGPL-2.1-or-later",
    "LGPL-3.0",
    "LGPL-3.0-only",
    "LGPL-3.0-or-later",
    "AGPL-3.0",
    "AGPL-3.0-only",
    "AGPL-3.0-or-later",
    "MPL-2.0",
    "EPL-1.0",
    "EPL-2.0",
    "CC-BY-SA-4.0",
    "OFL-1.1",
];
// The exceptions a free licence may carry ("GPL-2.0-only WITH Classpath-exception-2.0"): each only gives more
// permission.
pub const FREE_EXCEPTIONS: [&str; 5] = [
    "Classpath-exception-2.0",
    "LLVM-exception",
    "GCC-exception-3.1",
    "Autoconf-exception-3.0",
    "Bison-exception-2.2",
];

// What a non-free licence allows, in one plain sentence, and the limit on its use that Haskap asks the person
// about before a plan uses it ("non-commercial"; "" when Haskap does not ask: a program used on the person's own
// plan or key is that subscription's own terms).
pub const NON_FREE_TERMS: [(&str, &str, &str); 19] = [
    (
        "CC-BY-NC-4.0",
        "Free for non-commercial use only",
        "non-commercial",
    ),
    (
        "CC-BY-NC-SA-4.0",
        "Free for non-commercial use only; changed copies keep the same licence",
        "non-commercial",
    ),
    (
        "CC-BY-NC-ND-4.0",
        "Free for non-commercial use only, and only as published",
        "non-commercial",
    ),
    (
        "CC-BY-NC-3.0",
        "Free for non-commercial use only",
        "non-commercial",
    ),
    (
        "CC-BY-NC-SA-3.0",
        "Free for non-commercial use only; changed copies keep the same licence",
        "non-commercial",
    ),
    (
        "PolyForm-Noncommercial-1.0.0",
        "Free for non-commercial use only",
        "non-commercial",
    ),
    (
        "proprietary",
        "Used under its maker's own terms; it may not be copied or changed",
        "",
    ),
    // One of the person's custom entries whose maker states none (harness.custom_entries): they saw that when
    // they approved it, so a plan asks nothing.
    ("LicenseRef-not-stated", "Its maker states no licence", ""),
    (
        "LicenseRef-proprietary",
        "Used under its maker's own terms; it may not be copied or changed",
        "",
    ),
    // GitHub's CodeQL Terms and Conditions (the CodeQL CLI's LICENSE.md): use on open-source code, for academic
    // research or a demonstration only, unless the person's organisation has a GitHub Advanced Security
    // licence.
    (
        "LicenseRef-GitHub-CodeQL-Terms",
        "Free only for open-source code, academic research and demonstrations; any other code needs a GitHub Advanced Security licence",
        "open-source-only",
    ),
    // The GitHub Copilot CLI License (github/copilot-cli's LICENSE.md, the npm packages' LICENSE.md): installed
    // and run as published, redistributed unmodified only as part of an application that does more than it; its
    // models are reached on the person's own connection.
    (
        "LicenseRef-GitHub-Copilot-CLI",
        "Free from GitHub to install and run as published; it may not be copied or changed",
        "",
    ),
    // Google's Android Software Development Kit License Agreement: the SDK may be used only to develop apps for
    // compatible implementations of Android, and the person accepts it in the entry's Setup before it is
    // installed (harness.entries.licence_accept).
    (
        "LicenseRef-Android-SDK-License",
        "Free from Google, only for making apps for Android, once you accept Google's licence agreement; it may not be copied or changed",
        "android-apps",
    ),
    // Rowan Scientific's own terms (its skill's SKILL.md: "Proprietary (API key required)"; its Terms of
    // Service, https://labs.rowansci.com/terms-of-service, last updated September 17, 2025): its hosted
    // service, with its documentation, used with the person's own Rowan account and credits, for research,
    // development and education; what the account's plan includes is the person's to say, so Haskap asks.
    (
        "LicenseRef-Rowan-Terms",
        "Used with your own Rowan account under Rowan's Terms of Service: free credits each week, more paid; it may not be copied or changed",
        "own-plan",
    ),
    // MotherDuck's terms of service (its Master Subscription Agreement): its DuckDB extension is licensed to
    // its customers, to install for reaching MotherDuck's service on their own account; the person accepts the
    // terms in the entry's Setup before it is installed.
    (
        "LicenseRef-MotherDuck-Terms",
        "Free from MotherDuck to install for using MotherDuck on your own account, once you accept MotherDuck's terms of service; it may not be copied or changed",
        "",
    ),
    // The Commons Clause License Condition v1.0 on the LGPL 2.1 (opengrep-rules' LICENSE, the Semgrep rules it
    // forked): used and changed as the LGPL allows, but never sold, nor a paid product or service (hosting,
    // consulting, support) whose value comes from it; the person accepts it in the entry's Setup before it is
    // fetched.
    (
        "LicenseRef-Commons-Clause-LGPL-2.1",
        "Free to use and change, but not to sell, nor to sell a product or service whose value comes from it (the Commons Clause), once you accept its licence",
        "",
    ),
    // Valve's Steam Subscriber Agreement, which SteamCMD is used under with the person's own Steam account
    // (publishing a game also needs their Steamworks partner account); the person accepts it in the entry's
    // Setup before it is installed.
    (
        "LicenseRef-Steam-Subscriber-Agreement",
        "Used with your own Steam account under Valve's Steam Subscriber Agreement, once you accept it; it may not be copied or changed",
        "own-plan",
    ),
    // Unity's Terms of Service, which the Unity CLI and the person's own Unity editors are used under with
    // their own Unity account and licence; an agent may use Unity only through the Unity CLI (17.2(ff), section
    // 26 "Authorized Agentic Access"); the person accepts them in the entry's Setup before it is installed.
    (
        "LicenseRef-Unity-Terms-of-Service",
        "Used with your own Unity account and licence under Unity's Terms of Service, once you accept them; an agent drives Unity only through the Unity CLI; it may not be copied or changed",
        "own-plan",
    ),
    // Epic's Unreal Engine End User License Agreement, which the person's own Unreal Engine installation is
    // used under: free below its revenue thresholds, seats or royalties above them, and never "as prompt-based
    // input where the Generative AI Program trains on input data" (its 6(e)); the person accepts it in the
    // entry's Setup.
    (
        "LicenseRef-Unreal-Engine-EULA",
        "Used on your own Unreal Engine installation under Epic's Unreal Engine EULA, once you accept it: free below its revenue thresholds, seats or a royalty above them; it may not be copied or changed",
        "unreal-eula",
    ),
    // No licence at all (Paper2All: no licence file, none named in its README): its authors keep every right,
    // so no one has their permission to use, change or share it (choosealicense.com's "No License", which the
    // person accepts in the entry's Setup before it is fetched from its own repository); it is used at the
    // person's own discretion.
    (
        "LicenseRef-No-Licence",
        "No licence: its authors have given no one permission to use, change or share it, so you use it at your own discretion, once you accept that; it may not be copied or changed",
        "no-licence",
    ),
];
// A non-free licence this table does not know: Haskap cannot say what it allows, so it asks.
const UNKNOWN: (&str, &str) = (
    "Not an open-source licence Haskap knows; its licence text says what it allows",
    "unknown",
);

// How a licence id is written for people where its SPDX id is not how it is known.
pub const SHOWN: [(&str, &str); 19] = [
    ("CC-BY-NC-4.0", "CC BY-NC 4.0"),
    ("CC-BY-NC-SA-4.0", "CC BY-NC-SA 4.0"),
    ("CC-BY-NC-ND-4.0", "CC BY-NC-ND 4.0"),
    ("CC-BY-NC-3.0", "CC BY-NC 3.0"),
    ("CC-BY-NC-SA-3.0", "CC BY-NC-SA 3.0"),
    ("CC-BY-4.0", "CC BY 4.0"),
    ("CC-BY-SA-4.0", "CC BY-SA 4.0"),
    ("CC0-1.0", "CC0 1.0"),
    (
        "PolyForm-Noncommercial-1.0.0",
        "PolyForm Noncommercial 1.0.0",
    ),
    ("LicenseRef-GitHub-CodeQL-Terms", "GitHub CodeQL Terms"),
    ("LicenseRef-Android-SDK-License", "Android SDK License"),
    (
        "LicenseRef-GitHub-Copilot-CLI",
        "GitHub Copilot CLI License",
    ),
    ("LicenseRef-Rowan-Terms", "Rowan Terms"),
    ("LicenseRef-MotherDuck-Terms", "MotherDuck Terms"),
    (
        "LicenseRef-Commons-Clause-LGPL-2.1",
        "LGPL 2.1 with the Commons Clause",
    ),
    (
        "LicenseRef-Steam-Subscriber-Agreement",
        "Steam Subscriber Agreement",
    ),
    (
        "LicenseRef-Unity-Terms-of-Service",
        "Unity Terms of Service",
    ),
    ("LicenseRef-Unreal-Engine-EULA", "Unreal Engine EULA"),
    ("LicenseRef-No-Licence", "No licence"),
];

// How deep an expression's brackets are read, and how many licences one may join: what is past either cannot be
// read, so it is not free.
const DEEPEST: usize = 200;
const MOST: usize = 900;

// A parsed expression. Precedence as SPDX gives it: WITH binds tightest, then AND, then OR.
enum Node {
    Id(String),
    With(String, String),
    And(Box<Node>, Box<Node>),
    Or(Box<Node>, Box<Node>),
}

struct Parser<'a> {
    left: std::vec::IntoIter<&'a str>,
    deep: usize,
    joined: usize,
}

fn is_word(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b".+:-".contains(&b)
}

// Returns: The tokens of SPDX expression ``expr``, None for an empty one or a character no SPDX expression has.
fn tokens(expr: &str) -> Option<Vec<&str>> {
    let mut out = Vec::new();
    let mut left = expr.trim_matches(is_space);
    while let Some(first) = left.bytes().next() {
        let n = match first {
            b'(' | b')' => 1,
            _ => left.bytes().take_while(|b| is_word(*b)).count(),
        };
        if n == 0 {
            return None;
        }
        out.push(&left[..n]);
        left = left[n..].trim_start_matches(is_space);
    }
    (!out.is_empty()).then_some(out)
}

impl Parser<'_> {
    fn takes(&mut self, word: &str) -> bool {
        let next = self.left.as_slice().first();
        let is = next.is_some_and(|t| t.eq_ignore_ascii_case(word));
        if is {
            self.left.next();
        }
        is
    }

    fn atom(&mut self) -> Option<Node> {
        let t = self.left.next()?;
        if t == "(" {
            self.deep += 1;
            if self.deep > DEEPEST {
                return None;
            }
            let node = self.either()?;
            self.deep -= 1;
            return (self.left.next()? == ")").then_some(node);
        }
        if ["AND", "OR", "WITH", ")"]
            .iter()
            .any(|w| t.eq_ignore_ascii_case(w))
        {
            return None;
        }
        Some(if self.takes("WITH") {
            Node::With(t.into(), self.left.next()?.into())
        } else {
            Node::Id(t.into())
        })
    }

    fn joins(&mut self) -> Option<()> {
        self.joined += 1;
        (self.joined < MOST).then_some(())
    }

    fn both(&mut self) -> Option<Node> {
        let mut node = self.atom()?;
        while self.takes("AND") {
            self.joins()?;
            node = Node::And(node.into(), self.atom()?.into());
        }
        Some(node)
    }

    fn either(&mut self) -> Option<Node> {
        let mut node = self.both()?;
        while self.takes("OR") {
            self.joins()?;
            node = Node::Or(node.into(), self.both()?.into());
        }
        Some(node)
    }
}

// Returns: Expression ``expr`` parsed, None when it cannot be read.
fn parse(expr: &str) -> Option<Node> {
    let mut parser = Parser {
        left: tokens(expr)?.into_iter(),
        deep: 0,
        joined: 0,
    };
    let tree = parser.either()?;
    parser.left.next().is_none().then_some(tree)
}

// Returns: The SPDX id as the list writes it ("mit" is "MIT"; "GPL-2.0+" is "GPL-2.0-or-later").
fn canon(id: &str) -> String {
    let id = match id.strip_suffix('+') {
        Some(id) => format!("{id}-or-later"),
        None => id.into(),
    };
    let terms = NON_FREE_TERMS.iter().map(|(id, ..)| *id);
    let known = PERMISSIVE
        .into_iter()
        .chain(COPYLEFT)
        .chain(terms)
        .chain(FREE_EXCEPTIONS);
    let mut known = known.filter(|k| k.eq_ignore_ascii_case(&id));
    known.next().map_or(id.clone(), Into::into)
}

fn is_listed(id: &str) -> bool {
    let id = canon(id);
    PERMISSIVE.contains(&&*id) || COPYLEFT.contains(&&*id)
}

impl Node {
    fn free(&self) -> bool {
        match self {
            Node::Id(id) => is_listed(id),
            Node::With(id, exception) => {
                is_listed(id) && FREE_EXCEPTIONS.contains(&&*canon(exception))
            }
            Node::And(a, b) => a.free() && b.free(),
            Node::Or(a, b) => a.free() || b.free(),
        }
    }

    // Returns: Whether it can be taken under permissive licences only (every id of it is one, or a side of an
    //   OR is).
    fn permissive(&self) -> bool {
        match self {
            Node::Id(id) => PERMISSIVE.contains(&&*canon(id)),
            Node::With(..) => false,
            Node::And(a, b) => a.permissive() && b.permissive(),
            Node::Or(a, b) => a.permissive() || b.permissive(),
        }
    }

    fn ids(&self, out: &mut Vec<String>) {
        match self {
            Node::Id(id) | Node::With(id, _) => out.push(canon(id)),
            Node::And(a, b) | Node::Or(a, b) => {
                a.ids(out);
                b.ids(out);
            }
        }
    }
}

// Returns: Whether licence expression ``expr`` is free: a single id on the list (with a free exception, if any);
//   "A OR B" when either is; "A AND B" when both are. An expression that cannot be read is not free.
pub fn is_free(expr: &str) -> bool {
    parse(expr).is_some_and(|tree| tree.free())
}

// Returns: The ids named in ``expr`` (SPDX's spelling where known); [expr] when it cannot be read.
pub fn ids_of(expr: &str) -> Vec<String> {
    let Some(tree) = parse(expr) else {
        return vec![expr.into()];
    };
    let mut out = Vec::new();
    tree.ids(&mut out);
    out
}

// Returns: Licence expression ``expr`` as people know it ("CC-BY-NC-4.0" is "CC BY-NC 4.0").
pub fn shown(expr: &str) -> String {
    let mut ids = SHOWN;
    ids.sort_by_key(|(id, _)| std::cmp::Reverse(id.len()));
    let of_id = |b: &u8| b.is_ascii_alphanumeric() || b".-".contains(b);
    let mut said = expr.to_string();
    for (id, name) in ids {
        let (mut out, mut from) = (String::new(), 0);
        let mut at = 0;
        while let Some(i) = said[at..].find(id).map(|i| i + at) {
            let bytes = said.as_bytes();
            let end = i + id.len();
            let whole = !(i > 0 && of_id(&bytes[i - 1])) && !bytes.get(end).is_some_and(of_id);
            at = i + 1;
            if whole {
                out += &said[from..i];
                out += name;
                (from, at) = (end, end);
            }
        }
        out += &said[from..];
        said = out;
    }
    said
}

// Returns: (what licence ``expr`` allows in one plain sentence, the limit on its use Haskap asks about:
//   "non-commercial", "unknown", or "" when it asks nothing).
pub fn terms(expr: &str) -> (&'static str, &'static str) {
    if is_free(expr) {
        if parse(expr).is_some_and(|tree| tree.permissive()) {
            return ("Free to use, change and share, for any purpose", "");
        }
        return (
            "Free to use, change and share, for any purpose; changed copies keep the same licence",
            "",
        );
    }
    for id in ids_of(expr) {
        if let Some((_, says, limit)) = NON_FREE_TERMS.iter().find(|(k, ..)| *k == id) {
            return (says, limit);
        }
    }
    UNKNOWN
}

#[pyo3::pymodule(submodule, name = "areas")]
pub mod part {
    use pyo3::prelude::*;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("PERMISSIVE", super::PERMISSIVE)?;
        module.add("COPYLEFT", super::COPYLEFT)?;
        module.add("FREE_EXCEPTIONS", super::FREE_EXCEPTIONS)?;
        module.add("NON_FREE_TERMS", super::NON_FREE_TERMS)?;
        module.add("SHOWN", super::SHOWN)
    }

    #[pyfunction]
    fn is_free(expr: &str) -> bool {
        super::is_free(expr)
    }

    #[pyfunction]
    fn ids_of(expr: &str) -> Vec<String> {
        super::ids_of(expr)
    }

    #[pyfunction]
    fn shown(expr: &str) -> String {
        super::shown(expr)
    }

    #[pyfunction]
    fn terms(expr: &str) -> (&'static str, &'static str) {
        super::terms(expr)
    }
}
