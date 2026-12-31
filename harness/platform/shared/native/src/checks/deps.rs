// harness/platform/shared/native/src/checks/deps.rs
// Purpose: The dependency lines of a unified diff: its files and hunks, and what each changed line of a
//   manifest or a lockfile adds or removes, read line by line or hunk by hunk.
// Used by: harness/checks/deps.py, which also compares the files that are read by their structure;
//   harness/runtime/dep_files.py (the names, versions and requirements of both).

use std::collections::HashSet;

use pyo3::prelude::*;

use crate::pyre::{Halves, Lazy, Re, is_space, lines, lower, one_line, strip};

const MANIFESTS: [&str; 12] = [
    "requirements.txt",
    "requirements-dev.txt",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "Pipfile",
    "package.json",
    "go.mod",
    "Cargo.toml",
    "Gemfile",
    "pom.xml",
    "build.gradle",
];
// Lockfiles. A change that edits only a lockfile changes what is installed while no manifest line changes:
// then its pinned versions are the dependency changes. Each name is the entry's nearest name line in the hunk
// (one line above in every format below).
const LOCKS: [&str; 11] = [
    "uv.lock",
    "poetry.lock",
    "pdm.lock",
    "Cargo.lock",
    "pylock.toml",
    "Pipfile.lock",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "go.sum",
    "Gemfile.lock",
];
// The sections of a package.json that name dependencies.
const JS_SECTIONS: [&str; 6] = [
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
    "overrides",
    "resolutions",
];

macro_rules! patterns {
    ($($name:ident = $pattern:expr, $flags:expr;)*) => {
        $(static $name: Lazy = Lazy::new(|| Re::new($pattern, $flags));)*
    };
}

// (Each is asked of one line, which has no line's end in it: \Z is where Python's own would end.)
patterns! {
    PY_REQ = r#"^\s*['"]?([A-Za-z0-9][A-Za-z0-9._-]{0,64})\s*(\[[^\]]*\])?\s*([<>=!~^@;].*)?['"]?,?\s*\Z"#, "";
    // A line of a requirements file that installs from an address or a folder, not by a name.
    PY_FROM = r"^(?:-e\s+|--editable[\s=]+)?((?:git|hg|svn|bzr)\+\S+|https?://\S+|file:\S+)|^(?:-e\s+|--editable[\s=]+)(\S+)", "";
    JS_DEP = r#"^\s*"([^"]+)"\s*:\s*"([^"]+)"\s*,?\s*\Z"#, "";
    JS_OPEN = r#"^(\s*)"([^"]+)"\s*:\s*\{\s*\Z"#, "";
    GO_REQ = r"^(?:require\s+)?([A-Za-z0-9][^\s()]*/\S+)\s+(v\d\S*)(?:\s*//.*)?\Z", "";
    // What a Gemfile's line says of a gem that is not RubyGems' own.
    GEM_FROM = r"(?::?(?:git|github|gist|bitbucket|path|source)\s*(?::|=>)|git_source).*\Z", "";
    GEM = r#"^gem\s+['"]([^'"]+)['"](?:\s*,\s*['"]([^'"]+)['"])?"#, "";
    GRADLE = r#"^\w+\s*\(?\s*['"]([^'":\s]+:[^'":\s]+)(?::([^'"\s]+))?['"]"#, "";
    POM_NAME = r"<artifactId>\s*([^<\s]+)\s*</artifactId>", "";
    POM_VERSION = r"<version>\s*([^<\s]+)\s*</version>", "";
    TOML_LOCK_NAME = r#"^\s*name\s*=\s*"([^"]+)"\s*\Z"#, "";
    JSON_LOCK_NAME = r#"^\s*"(?:[^"]*node_modules/)?([^"]+)"\s*:\s*\{\s*\Z"#, "";
    YARN_LOCK_NAME = r#"^"?(@?[^@\s"]+)@[^\n]*:\s*\Z"#, "";
    LOCK_VERSION = r#"^\s*"?version"?\s*[:=]?\s*"?=*([^",\s]+)"?,?\s*\Z"#, "";
    GO_SUM_LINE = r"^(\S+) (v[^\s/]+)(?:/go\.mod)? h1:\S+\Z", "";
    GEM_LOCK_LINE = r"^ {4}([A-Za-z0-9_.-]+) \(([^)]+)\)\Z", "";
    HUNK = r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", "";
    TOML_HEADER = r"^\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?\Z", "";
    TOML_KEY = r#"^\s*("[^"]+"|'[^']+'|[A-Za-z0-9_.-]+)\s*=\s*(.*)\Z"#, "";
    TOML_STR = r#""((?:[^"\\]|\\.)*)"|'([^']*)'"#, "";
    TOML_VERSION = r#"version\s*=\s*"([^"]*)""#, "";
    YAML_ENTRY = r##"^\s+['"]?(@?[^\s'":]+)['"]?:\s*['"]?([^'"\s#{\[|>][^'"#]*?)['"]?\s*(#.*)?\Z"##, "";
    PNPM_VERSION_LINE = r#"^lockfileVersion:\s*['"]?([^'"\s]+)['"]?\s*\Z"#, "";
    PNPM_KEY = r#"^ {2}['"]?(/?[^\s'"]+?)['"]?:\s*(\{\})?\s*\Z"#, "";
    PNPM_NAME = r#"^\s+['"]?(@?[^\s'":]+)['"]?:\s*\Z"#, "";
    PNPM_PIN = r#"^\s{2,}['"]?(@?[^\s'":]+)['"]?:\s*['"]?(\d[^\s'"]*)['"]?\s*\Z"#, "";
    PNPM_RESOLVED = r#"^\s+version:\s*['"]?(\d[^\s'"]*)['"]?\s*\Z"#, "";
    PEP508 = r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(\[[^\]]*\])?\s*(.*)\Z", "s";
    PEERS = r"\(.*\)$", "";
    OLD_KEY = r"^/(?:@[^/]+/)?[^/@]+/\d", "";
    DIGIT = r"^\d", "";
}

// One dependency added or removed in a manifest or a lockfile: its file, its name, its version or range ("" when
// the line gives none), and whether it is added.
type Change = (String, String, String, bool);

// What one file's lines say: the manifest's changes, the lockfile's, and the versions of a pnpm lockfile named.
type Changes = (Vec<Change>, Vec<Change>, Vec<String>);

// Returns: The file name of ``path``.
fn leaf(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or(path)
}

// Returns: A diff header path without surrounding white space and its a/ or b/ prefix.
fn bare(path: &str) -> &str {
    let path = strip(path);
    let cut = path.strip_prefix("a/").or(path.strip_prefix("b/"));
    cut.unwrap_or(path)
}

// Returns: A changed manifest line's name and version, by the file's format (package.json, go.mod, Gemfile (with
//   where a gem comes from when that is not RubyGems), build.gradle, pom.xml with ``near`` as its nearest
//   artifactId, quoted setup.py requirements, requirement lines and addresses of .txt/.toml/.cfg/Pipfile); None
//   when the line declares no dependency.
fn declared(manifest: &str, body: &str, near: &str) -> Option<(String, String)> {
    let leaf = leaf(manifest);
    if manifest.ends_with("package.json") {
        let js = JS_DEP.search(body)?;
        return Some((js.text(1).into(), js.text(2).into()));
    }
    if leaf == "go.mod" {
        let go = GO_REQ.search(body)?;
        return Some((go.text(1).into(), go.text(2).into()));
    }
    if leaf == "Gemfile" {
        let gem = GEM.search(body)?;
        let from = GEM_FROM.search(body);
        let version = from.map_or(gem.text(2), |from| from.text(0));
        return Some((gem.text(1).into(), version.into()));
    }
    if leaf == "build.gradle" {
        let found = GRADLE.search(body)?;
        return Some((found.text(1).into(), found.text(2).into()));
    }
    if leaf == "pom.xml" {
        let version = POM_VERSION.search(body)?;
        return (!near.is_empty()).then(|| (near.into(), version.text(1).into()));
    }
    if leaf == "setup.py" && !body.starts_with(['\'', '"']) {
        // (Only a quoted requirement is one.)
        return None;
    }
    let ends = [".txt", ".toml", ".cfg", "Pipfile", "setup.py"];
    if !ends.iter().any(|end| manifest.ends_with(end)) {
        return None;
    }
    if leaf.ends_with(".txt")
        && let Some(at) = PY_FROM.search(body)
    {
        let place = at.get(1).filter(|p| !p.is_empty()).unwrap_or(at.text(2));
        let name = place.rsplit('/').next().unwrap_or(place);
        return Some((name.into(), format!("@ {place}")));
    }
    let py = PY_REQ.search(body)?;
    if body.starts_with('[') {
        return None;
    }
    let spec = py.text(3).trim_matches([' ', ',', '"', '\'']);
    Some((py.text(1).into(), spec.into()))
}

// Reads one line of a lockfile hunk: a name line is kept in ``near``; a changed version (or a go.sum or
//   Gemfile.lock entry line) is added to ``out`` with the entry's name.
fn lock_line(lock: &str, mark: char, body: &str, out: &mut Vec<Change>, near: &mut String) {
    for pattern in [&GO_SUM_LINE, &GEM_LOCK_LINE] {
        if let Some(m) = pattern.search(body) {
            if mark != ' ' {
                out.push((lock.into(), m.text(1).into(), m.text(2).into(), mark == '+'));
            }
            return;
        }
    }
    for pattern in [&TOML_LOCK_NAME, &JSON_LOCK_NAME, &YARN_LOCK_NAME] {
        let Some(m) = pattern.search(body) else {
            continue;
        };
        let part = ["packages", "dependencies", "default", "develop", "_meta"];
        if !(lock.ends_with(".json") && part.contains(&m.text(1))) {
            *near = m.text(1).into();
            return;
        }
    }
    if mark != ' '
        && body.contains("version")
        && let Some(v) = LOCK_VERSION.search(body)
    {
        let name = if near.is_empty() {
            format!("(an entry of {lock})")
        } else {
            near.clone()
        };
        out.push((lock.into(), name, v.text(1).into(), mark == '+'));
    }
}

// Reads one file's part of a diff line by line.
// Returns: (manifest changes, lockfile version changes). In package.json only the dependency sections count (not
//   scripts or the package's own version); a deleted manifest's lines count as removals under its old path.
fn line_changes(lines: &[String]) -> (Vec<Change>, Vec<Change>) {
    let (mut changes, mut locked) = (vec![], vec![]);
    let (mut current, mut old) = ("<unknown>", "<unknown>");
    let (mut in_manifest, mut in_lock) = (false, false);
    // package.json: the section a line is in, None while the hunk has not shown it.
    let mut section: Option<String> = None;
    let mut depth = -1i64;
    // pom.xml's artifactId, a lockfile's entry name.
    let mut near = String::new();
    for raw in lines {
        if let Some(path) = raw.strip_prefix("--- ") {
            old = bare(path);
            continue;
        }
        if let Some(path) = raw.strip_prefix("+++ ") {
            current = bare(path);
            if current == "/dev/null" {
                // (A deleted manifest removes what it declared.)
                current = old;
            }
            in_manifest = MANIFESTS.contains(&leaf(current));
            in_lock = LOCKS.contains(&leaf(current));
            continue;
        }
        if raw.starts_with("@@") || raw.starts_with("diff ") {
            (section, depth) = (None, -1);
            near.clear();
            continue;
        }
        if !(in_manifest || in_lock) || raw.starts_with("index ") {
            continue;
        }
        let Some(mark @ ('+' | '-' | ' ')) = raw.chars().next() else {
            continue;
        };
        let body = &raw[1..];
        if in_lock {
            lock_line(current, mark, body, &mut locked, &mut near);
            continue;
        }
        let stripped = strip(body);
        if current.ends_with("package.json") {
            let indent = body.chars().take_while(|c| is_space(*c)).count() as i64;
            if stripped == "{" {
                (section, depth) = (Some(String::new()), indent);
            } else if let Some(opened) = JS_OPEN.search(body) {
                (section, depth) = (Some(opened.text(2).into()), indent);
            } else if matches!(stripped, "}" | "},") && section.is_some() && indent <= depth {
                (section, depth) = (Some(String::new()), indent - 2);
            }
        }
        if current.ends_with("pom.xml")
            && let Some(name) = POM_NAME.search(stripped)
        {
            near = name.text(1).into();
        }
        if mark == ' '
            || stripped.is_empty()
            || stripped.starts_with(['#'])
            || stripped.starts_with("//")
        {
            continue;
        }
        let elsewhere = section
            .as_deref()
            .is_some_and(|s| !JS_SECTIONS.contains(&s));
        if current.ends_with("package.json") && elsewhere {
            // (A script, the package's own version, ...)
            continue;
        }
        if let Some((name, spec)) = declared(current, stripped, &near) {
            changes.push((current.into(), name, spec, mark == '+'));
        }
    }
    (changes, locked)
}

// ------------------------------------------------------------------ hunk by hunk

// [project] and [tool.poetry] metadata: never a package, whatever table.
const PY_META: [&str; 31] = [
    "name",
    "version",
    "description",
    "readme",
    "requires-python",
    "license",
    "license-files",
    "authors",
    "maintainers",
    "keywords",
    "classifiers",
    "urls",
    "scripts",
    "gui-scripts",
    "entry-points",
    "dynamic",
    "import-names",
    "import-namespaces",
    "homepage",
    "repository",
    "documentation",
    "packages",
    "include",
    "exclude",
    "build-backend",
    "backend-path",
    "python",
    "requires",
    "dependencies",
    "optional-dependencies",
    "dev-dependencies",
];
// Arrays of requirement strings: (table, key), key "" for every key.
const DEP_ARRAYS: [(&str, &str); 7] = [
    ("project", "dependencies"),
    ("project.optional-dependencies", ""),
    ("build-system", "requires"),
    ("dependency-groups", ""),
    ("tool.uv", "dev-dependencies"),
    ("tool.uv", "override-dependencies"),
    ("tool.pdm.dev-dependencies", ""),
];
const PNPM_NOT_NAMES: [&str; 20] = [
    "specifier",
    "version",
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "packages",
    "snapshots",
    "importers",
    "settings",
    "overrides",
    "specifiers",
    "resolution",
    "engines",
    "peerDependencies",
    "peerDependenciesMeta",
    "transitivePeerDependencies",
    "catalogs",
    "patchedDependencies",
    "cpu",
    "os",
];

// Returns: Whether ``table`` is a Poetry dependency table.
fn is_poetry(table: &str) -> bool {
    let group = table.strip_prefix("tool.poetry.group.");
    let group = group.and_then(|t| t.strip_suffix(".dependencies"));
    matches!(
        table,
        "tool.poetry.dependencies" | "tool.poetry.dev-dependencies"
    ) || group.is_some_and(|g| !g.is_empty() && !g.contains('.'))
}

// Returns: Whether strings in array ``key`` of ``table`` are requirements; an unknown table or key counts unless
//   what is known rules it out.
fn is_dep_array(table: Option<&str>, key: Option<&str>) -> bool {
    match (table, key) {
        (None, None) => true,
        (None, Some(key)) => {
            matches!(
                key,
                "dependencies" | "requires" | "dev-dependencies" | "override-dependencies"
            ) || !PY_META.contains(&key)
        }
        (Some(table), key) => DEP_ARRAYS
            .iter()
            .any(|(t, k)| *t == table && (k.is_empty() || key.is_none_or(|key| key == *k))),
    }
}

// Returns: A PEP 508 requirement's name and what follows it (its extras dropped, white space collapsed), None
//   when it does not start with a name.
fn pep508(text: &str) -> Option<(String, String)> {
    let m = PEP508.search(text)?;
    Some((m.text(1).into(), one_line(m.text(3))))
}

type Row = (bool, String, String);

// Adds the requirement strings on a line to ``rows``; with ``strict``, a string outside a known array counts only
//   if it reads as a requirement.
fn requirements(added: bool, text: &str, strict: bool, rows: &mut Vec<Row>) {
    for m in TOML_STR.all(text) {
        let Some((name, spec)) = pep508(m.get(1).unwrap_or(m.text(2))) else {
            continue;
        };
        if strict && !spec.is_empty() && !spec.starts_with(|c| "<>=!~^@;([".contains(c)) {
            continue;
        }
        rows.push((added, name, spec));
    }
}

// Returns: ``rows`` as changes of ``path``, without what is removed and added unchanged.
fn changed(path: &str, rows: Vec<Row>) -> Vec<Change> {
    let of = |added: bool| -> HashSet<(String, String)> {
        let rows = rows.iter().filter(|r| r.0 == added);
        rows.map(|r| (r.1.clone(), r.2.clone())).collect()
    };
    let (added, removed) = (of(true), of(false));
    let same = |n: &str, s: &str| {
        let row = (n.to_string(), s.to_string());
        added.contains(&row) && removed.contains(&row)
    };
    let kept: Vec<Row> = rows.into_iter().filter(|r| !same(&r.1, &r.2)).collect();
    kept.into_iter()
        .map(|(a, n, s)| (path.into(), n, s, a))
        .collect()
}

// Returns: The version a pnpm lockfile resolved, without the peers it was resolved with.
fn resolved(text: &str) -> String {
    let text = strip(text);
    if text.starts_with("link:") || text.starts_with("file:") {
        return text.into();
    }
    let text = PEERS.swap(text, "");
    if DIGIT.is_in(&text) {
        return text.split('_').next().unwrap_or_default().into();
    }
    text
}

// Returns: The name and version in a pnpm lockfile's packages or snapshots key (5.x "/name/1.0.0_peer", 6.x
//   "/name@1.0.0(peer)", 9.x "name@1.0.0(peer)"; ``major`` "" to guess from the key); None when either is empty,
//   the name has "://" or the version does not start with a digit.
fn package_key(key: &str, major: &str) -> Option<(String, String)> {
    let key = PEERS.swap(strip(key), "");
    let (name, version) = if major == "5" || (major.is_empty() && OLD_KEY.is_in(&key)) {
        let (name, version) = key.trim_start_matches('/').rsplit_once('/')?;
        (name, version.split('_').next().unwrap_or_default())
    } else {
        key.trim_start_matches('/').rsplit_once('@')?
    };
    let sound = !name.is_empty() && !name.contains("://") && DIGIT.is_in(version);
    sound.then(|| (name.into(), version.into()))
}

// A hunk: its new start, its new length, and each line with its mark.
type Hunk = (usize, usize, Vec<(char, String)>);

// One file's part of a patch.
#[pyclass(frozen)]
struct PatchFile {
    halves: Halves,
    old: String,
    new: String,
    // Its part of the patch, headers included.
    lines: Vec<String>,
    hunks: Vec<Hunk>,
}

impl PatchFile {
    fn at(&self) -> &str {
        if self.new == "/dev/null" {
            &self.old
        } else {
            &self.new
        }
    }

    fn marked(&self) -> impl Iterator<Item = (char, &str)> {
        let each = self.hunks.iter().flat_map(|h| &h.2);
        each.map(|(mark, text)| (*mark, text.as_str()))
    }

    // Returns: The changes of a pyproject.toml, by the table and array each line is in.
    fn toml_changes(&self) -> Vec<Change> {
        let mut out = vec![];
        for (_, _, body) in &self.hunks {
            let mut table: Option<String> = None;
            // The open array's key; "" when opened out of view.
            let mut array: Option<String> = None;
            let mut rows: Vec<Row> = vec![];
            for (mark, text) in body {
                let line = strip(text);
                if line.is_empty() || line.starts_with('#') {
                    continue;
                }
                let kv = TOML_KEY.search(line);
                if kv.is_none()
                    && let Some(head) = TOML_HEADER.search(line)
                {
                    let parts = head.text(1).split('.');
                    let parts = parts.map(|p| strip(p).trim_matches(['"', '\'']));
                    table = Some(parts.collect::<Vec<_>>().join("."));
                    array = None;
                    continue;
                }
                if let Some(kv) = kv {
                    let key = kv.text(1).trim_matches(['"', '\'']);
                    let value = strip(kv.text(2));
                    if value.starts_with('[') {
                        let closed = value.matches('[').count() <= value.matches(']').count();
                        array = (!closed).then(|| key.into());
                        if *mark != ' ' && is_dep_array(table.as_deref(), Some(key)) {
                            requirements(*mark == '+', value, false, &mut rows);
                        }
                        continue;
                    }
                    if *mark == ' ' {
                        continue;
                    }
                    let poetry = match &table {
                        Some(table) => is_poetry(table),
                        None => !PY_META.contains(&key),
                    };
                    // A Poetry requirement is a string, a table or a list of them.
                    let sound = lower(key) != "python" && !key.contains('.');
                    if poetry && sound && value.starts_with(['"', '\'', '{']) {
                        let version = TOML_VERSION
                            .search(value)
                            .filter(|_| value.starts_with('{'));
                        let version = match version {
                            Some(version) => version.text(1),
                            None => value.trim_matches(['"', '\'']),
                        };
                        rows.push((*mark == '+', key.into(), version.into()));
                    }
                    continue;
                }
                if line.starts_with(']') {
                    array = None;
                    continue;
                }
                let is_text = TOML_STR.starts(line).is_some();
                if is_text && *mark != ' ' && is_dep_array(table.as_deref(), array.as_deref()) {
                    requirements(*mark == '+', line, true, &mut rows);
                }
            }
            out.extend(changed(self.at(), rows));
        }
        out
    }

    // Returns: A pnpm-lock.yaml's hunks as lockfile changes (package keys, pinned versions and resolved versions
    //   under a name line), and the lockfile versions its new side names.
    fn pnpm_changes(&self) -> Changes {
        let (mut rows, mut versions): (Vec<Row>, Vec<String>) = (vec![], vec![]);
        let is_name = |name: &str| !PNPM_NOT_NAMES.contains(&name) && name != "libc";
        for (_, _, body) in &self.hunks {
            let mut near = String::new();
            for (mark, text) in body {
                let (added, counts) = (*mark == '+', *mark != ' ');
                if *mark != '-'
                    && let Some(v) = PNPM_VERSION_LINE.search(text)
                {
                    versions.push(v.text(1).into());
                    continue;
                }
                let key = PNPM_KEY.search(text);
                if let Some((name, version)) = key.and_then(|k| package_key(k.text(1), "")) {
                    if counts {
                        rows.push((added, name, resolved(&version)));
                    }
                    continue;
                }
                if let Some(name) = PNPM_NAME.search(text).filter(|n| is_name(n.text(1))) {
                    near = name.text(1).into();
                    continue;
                }
                if let Some(pin) = PNPM_PIN.search(text).filter(|p| is_name(p.text(1))) {
                    if counts {
                        rows.push((added, pin.text(1).into(), resolved(pin.text(2))));
                    }
                    continue;
                }
                if counts
                    && !near.is_empty()
                    && let Some(found) = PNPM_RESOLVED.search(text)
                {
                    rows.push((added, near.clone(), resolved(found.text(1))));
                }
            }
        }
        (vec![], changed(self.at(), rows), versions)
    }

    // Returns: ``changes`` as Python's.
    fn told<'py>(&self, py: Python<'py>, changes: Vec<Change>) -> PyResult<Vec<Told<'py>>> {
        let each = changes.into_iter().map(|(file, name, spec, added)| {
            let text = |t: &str| self.halves.back(py, t);
            Ok((text(&file)?, text(&name)?, text(&spec)?, added))
        });
        each.collect()
    }
}

type Told<'py> = (
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    bool,
);

#[pymethods]
impl PatchFile {
    #[getter]
    fn old<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.halves.back(py, &self.old)
    }

    #[getter(new)]
    fn new_path<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.halves.back(py, &self.new)
    }

    // Returns: The file's path: the old one for a deletion, else the new one.
    #[getter]
    fn path<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.halves.back(py, self.at())
    }

    // Returns: The path's file name.
    #[getter]
    fn leaf<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.halves.back(py, leaf(self.at()))
    }

    // Returns: The path's directory ("" at the root).
    #[getter]
    fn top<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let top = self.at().rsplit_once('/').map_or("", |p| p.0);
        self.halves.back(py, top)
    }

    // Returns: What its changed lines declare, read line by line (line_changes).
    fn line_changes<'py>(&self, py: Python<'py>) -> PyResult<(Vec<Told<'py>>, Vec<Told<'py>>)> {
        let (changes, locked) = py.detach(|| line_changes(&self.lines));
        Ok((self.told(py, changes)?, self.told(py, locked)?))
    }

    // Returns: What its hunks alone (no whole file) say it changes, and the versions of a pnpm lockfile its new
    //   side names: pnpm lockfiles by their keys and names, Cargo.toml by every changed "name = value" line
    //   (which table it is in is not shown, so what the package says of itself is asked about too),
    //   pnpm-workspace.yaml by its changed "name: version" lines, pyproject.toml by the table and array each line
    //   is in. A requirement removed and added unchanged in one hunk is not a change.
    fn by_hunk<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<(Vec<Told<'py>>, Vec<Told<'py>>, Vec<String>)> {
        let (changes, locked, versions) = py.detach(|| match leaf(self.at()) {
            "pnpm-lock.yaml" => self.pnpm_changes(),
            "Cargo.toml" => {
                let (changes, locked) = line_changes(&self.lines);
                (changes, locked, vec![])
            }
            "pnpm-workspace.yaml" => {
                // (A catalog's or an override's; a nested setting is asked about too.)
                let mut rows = vec![];
                for (mark, text) in self.marked().filter(|m| m.0 != ' ') {
                    if let Some(e) = YAML_ENTRY.search(text) {
                        rows.push((mark == '+', e.text(1).into(), strip(e.text(2)).into()));
                    }
                }
                (changed(self.at(), rows), vec![], vec![])
            }
            _ => (self.toml_changes(), vec![], vec![]),
        });
        Ok((self.told(py, changes)?, self.told(py, locked)?, versions))
    }

    // Returns: The text of its hunks without the lines marked ``mark``: the whole file of an added or deleted one.
    fn without<'py>(&self, py: Python<'py>, mark: char) -> PyResult<Bound<'py, PyAny>> {
        let lines = self.marked().filter(|m| m.0 != mark).map(|m| m.1);
        self.halves.back(py, &lines.collect::<Vec<_>>().join("\n"))
    }

    // Returns: The file before the change: ``text``, the file after it, with its hunks undone, or None when they
    //   do not match it line for line (so a file other than the one the diff was taken from is never read as it).
    fn taken_back<'py>(
        &self,
        py: Python<'py>,
        text: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        let (halves, text) = self.halves.take(text)?;
        let new: Vec<&str> = text.split('\n').collect();
        let (mut out, mut pos): (Vec<&str>, usize) = (vec![], 0);
        for (start, length, body) in &self.hunks {
            // (A hunk of a file with nothing before it starts at line 0.)
            let at = if *length > 0 {
                match start.checked_sub(1) {
                    Some(at) => at,
                    None => return Ok(None),
                }
            } else {
                *start
            };
            if at < pos || at > new.len() {
                return Ok(None);
            }
            out.extend(&new[pos..at]);
            let mut i = at;
            for (mark, text) in body {
                if *mark != '-' {
                    let end = |t: &str| t.trim_end_matches('\r').len();
                    match new.get(i) {
                        Some(line) if line[..end(line)] == text[..end(text)] => i += 1,
                        _ => return Ok(None),
                    }
                }
                if *mark != '+' {
                    out.push(text);
                }
            }
            pos = i;
        }
        out.extend(&new[pos..]);
        Ok(Some(halves.back(py, &out.join("\n"))?))
    }
}

// Returns: The lines of ``patch``. Git ends one at a line feed alone, while what installs packages takes a lone carriage
//   return and the like for the end of one too: a line of a file that holds such is given as several, each with its mark,
//   so none passes for the start of another file, and no package behind one is passed over.
fn patch_lines(patch: &str) -> Vec<String> {
    let mut out = vec![];
    for raw in patch.strip_suffix('\n').unwrap_or(patch).split('\n') {
        let mark = raw.chars().next().filter(|c| matches!(c, '+' | '-' | ' '));
        let mut each = lines(raw).into_iter();
        out.push(each.next().unwrap_or_default().into());
        // (A header holds none.)
        out.extend(each.filter_map(|more| mark.map(|m| format!("{m}{more}"))));
    }
    out
}

// Returns: The patch split by file (a "---" line followed by "+++"), with its hunks read.
fn files(halves: Halves, patch: &str) -> Vec<PatchFile> {
    let lines = patch_lines(patch);
    let lines: Vec<&str> = lines.iter().map(String::as_str).collect();
    let mut out: Vec<PatchFile> = vec![];
    let mut pending: Option<&str> = None;
    let mut i = 0;
    while let Some(raw) = lines.get(i) {
        let next = lines.get(i + 1).and_then(|n| n.strip_prefix("+++ "));
        if let (Some(old), Some(new)) = (raw.strip_prefix("--- "), next) {
            let head = pending.take().into_iter().chain([*raw, lines[i + 1]]);
            out.push(PatchFile {
                halves,
                old: bare(old).into(),
                new: bare(new).into(),
                lines: head.map(String::from).collect(),
                hunks: vec![],
            });
            i += 2;
            continue;
        }
        if raw.starts_with("diff ") {
            pending = Some(raw);
        } else if let Some(file) = out.last_mut() {
            file.lines.push((*raw).into());
            if let Some(m) = HUNK.search(raw) {
                let number = |n: usize| crate::checks::whole(m.get(n).unwrap_or("1"));
                file.hunks.push((number(3), number(4), vec![]));
            } else if let Some(hunk) = file.hunks.last_mut()
                && let Some(mark @ ('+' | '-' | ' ')) = raw.chars().next()
            {
                hunk.2.push((mark, raw[1..].into()));
            }
        }
        i += 1;
    }
    out
}

// Returns: Whether ``path`` is a file whose changed lines are read for packages.
pub fn is_read(path: &str) -> bool {
    let name = leaf(path);
    MANIFESTS.contains(&name)
        || LOCKS.contains(&name)
        || matches!(name, "pnpm-lock.yaml" | "pnpm-workspace.yaml")
}

// What harness/checks/deps.py and harness/runtime/dep_files.py call.
#[pymodule(name = "deps")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::PatchFile;

    #[pyfunction]
    fn files(py: Python<'_>, patch: &Bound<'_, PyAny>) -> PyResult<Vec<PatchFile>> {
        let (halves, [patch]) = Halves::of([patch])?;
        Ok(py.detach(|| super::files(halves, &patch)))
    }

    #[pyfunction]
    fn pep508<'py>(
        text: &Bound<'py, PyAny>,
    ) -> PyResult<Option<(Bound<'py, PyAny>, Bound<'py, PyAny>)>> {
        let (halves, [read]) = Halves::of([text])?;
        let back = |t: &str| halves.back(text.py(), t);
        super::pep508(&read)
            .map(|(name, spec)| Ok((back(&name)?, back(&spec)?)))
            .transpose()
    }

    #[pyfunction]
    fn package_key<'py>(
        key: &Bound<'py, PyAny>,
        major: &str,
    ) -> PyResult<Option<(Bound<'py, PyAny>, Bound<'py, PyAny>)>> {
        let (halves, [read]) = Halves::of([key])?;
        let back = |t: &str| halves.back(key.py(), t);
        super::package_key(&read, major)
            .map(|(name, version)| Ok((back(&name)?, back(&version)?)))
            .transpose()
    }

    #[pyfunction]
    fn resolved<'py>(version: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let (halves, [read]) = Halves::of([version])?;
        halves.back(version.py(), &super::resolved(&read))
    }
}
