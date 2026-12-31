// harness/platform/shared/native/src/entries/pack_parts.rs
// Purpose: What a skill pack holds, found in its pinned source and judged: the folder of each skill it offers, the
//   parts of its plugins, and the hooks of a plugin as Haskap gives them to a host (each one's line, run through
//   Haskap's check first). Nothing leads out of the pack's source, whatever its links say.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/packs.py.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;

use super::packs;
use crate::data::{self, Any, Dict, as_dict, is};
use crate::files;
use crate::py::{Text, is_space, joined};
use crate::val::{self, Val};

// How a plugin's hook names its plugin's own folder, as Claude Code fills it in.
const ROOT: &str = "${CLAUDE_PLUGIN_ROOT}";
// The entries of a plugin that Haskap makes itself.
const MADE: [&str; 3] = ["skills", ".claude-plugin", "hooks"];

// Returns: The ValueError that says ``why`` of the pack ``name``.
fn unsound(name: &str, why: impl AsRef<[u8]>) -> PyErr {
    PyValueError::new_err(joined(&[&name, &": ", &why]))
}

// Returns: ``repr()`` of a list of ``all``.
fn list_repr(py: Python<'_>, all: Vec<Text>) -> PyResult<Text> {
    PyList::new(py, all)?.repr()?.extract()
}

// Returns: Whether ``path`` is inside ``root``, and is not it.
fn below(root: &Path, path: &Path) -> bool {
    path != root && path.starts_with(root)
}

fn folder_if(path: &Path) -> Option<PathBuf> {
    path.is_dir().then(|| path.into())
}

// Returns: ``word`` as a shell reads it whole (Python's shlex.quote).
fn quoted(word: &Text) -> Text {
    let bytes = word.as_ref();
    let plain = |b: &u8| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(b);
    if !bytes.is_empty() && bytes.iter().all(plain) {
        return word.clone();
    }
    let mut out = Text::part(b"'");
    for (n, part) in bytes.split(|b| *b == b'\'').enumerate() {
        if n > 0 {
            out.push("'\"'\"'");
        }
        out.push(part);
    }
    out.push("'");
    out
}

// Returns: The shell line hook ``h`` of a hooks.json runs: its command, or, in Claude Code's exec form (a program and
//   its ``args``), each of them as one word, the plugin's folder still named where a word begins with it.
fn line_of(h: &Any<'_>) -> PyResult<Text> {
    let command = data::text(&h.call_method1("get", ("command",))?)?;
    let args = h.call_method1("get", ("args",))?;
    let Ok(args) = args.cast::<PyList>() else {
        return Ok(command);
    };
    let word = |text: Text| {
        let rest = text.as_ref().strip_prefix(ROOT.as_bytes());
        let Some(rest) = rest.filter(|r| r.starts_with(b"/")) else {
            return quoted(&text);
        };
        let plain = |b: &u8| b.is_ascii_alphanumeric() || b"_./-".contains(b);
        if rest.iter().all(plain) {
            joined(&[&"\"", &ROOT, &rest, &"\""])
        } else {
            joined(&[&"\"", &ROOT, &"\"", &quoted(&Text::part(rest))])
        }
    };
    let mut out = word(command);
    for a in args {
        out.push(" ");
        out.push(word(data::string(&a)?));
    }
    Ok(out)
}

// Returns: The files of its plugin's own that hook line ``line`` runs, each by its path in the plugin's folder.
fn runs(line: &Text) -> Vec<Text> {
    let mut out = Vec::new();
    let mut rest = line.as_ref();
    let named = &ROOT.as_bytes()[..ROOT.len() - 1];
    while let Some(at) = memchr::memmem::find(rest, named) {
        rest = &rest[at + named.len()..];
        let after = rest.strip_prefix(b":-.").unwrap_or(rest);
        let Some(after) = after.strip_prefix(b"}") else {
            continue;
        };
        let after = after.strip_prefix(b"\"").unwrap_or(after);
        let Some(after) = after.strip_prefix(b"/") else {
            continue;
        };
        let mut end = 0;
        for piece in after.utf8_chunks() {
            let ends = |c: char| is_space(c) || "\"';|&<>".contains(c);
            if let Some(at) = piece.valid().find(ends) {
                end += at;
                break;
            }
            end += piece.valid().len() + piece.invalid().len();
        }
        if end > 0 {
            out.push(Text::part(&after[..end]));
            rest = &after[end..];
        }
    }
    out
}

// A plugin of a pack of several: its name, its folder, every other entry at its root by name, and its hooks, agents,
// commands and workflows folders where it has them.
type Plugin = (
    String,
    PathBuf,
    Vec<(Text, PathBuf)>,
    Option<PathBuf>,
    Option<PathBuf>,
    Option<PathBuf>,
    Option<PathBuf>,
);

// Returns: The plugin in folder ``rel`` of source ``src`` of pack ``pack``.
// Errors: ValueError for one that is missing, leads out or is named oddly.
fn plugin(py: Python<'_>, pack: &str, src: &Path, rel: &str) -> PyResult<Plugin> {
    static NAME: LazyLock<Regex> =
        LazyLock::new(|| Regex::new("^[a-z0-9][a-z0-9-]{0,63}$").expect("a pattern of our own"));
    // ("." for a source that is one plugin itself.)
    let root = files::resolve(py, &src.join(rel))?;
    if !root.starts_with(src) || !root.is_dir() {
        let why = format!("plugin folder {rel} is not a folder of its source");
        return Err(unsound(pack, why));
    }
    let own = files::json(&root.join(".claude-plugin").join("plugin.json"))?;
    let Some(given) = own.as_ref().and_then(|o| o.get("name")) else {
        let why = format!("{rel}/.claude-plugin/plugin.json cannot be read");
        return Err(unsound(pack, why));
    };
    let name = match given {
        Val::Str(name) => name.plain(),
        _ => None,
    };
    let Some(name) = name.filter(|n| NAME.is_match(n)) else {
        let given: Text = val::Names::default().python(py, given)?.repr()?.extract()?;
        let why = joined(&[
            &"plugin ",
            &rel,
            &" is named ",
            &given,
            &", not a plain name",
        ]);
        return Err(unsound(pack, why));
    };
    let entries = files::listed(&root, |_| true).map_err(|e| files::raised(py, &e, &root))?;
    let mut parts = Vec::new();
    for entry in entries {
        let own = files::named(entry.file_name().unwrap_or_default());
        if MADE.iter().any(|m| own.is(m)) {
            continue;
        }
        let real = files::resolve(py, &entry)?;
        if !below(&root, &real) {
            let why = joined(&[&rel, &"/", &own, &" leads out of its plugin"]);
            return Err(unsound(pack, why));
        }
        parts.push((own, real));
    }
    let hooks = root.join("hooks");
    let hooks = if hooks.is_dir() {
        let hooks = files::resolve(py, &hooks)?;
        if !below(&root, &hooks) || !hooks.join("hooks.json").is_file() {
            let why = format!("plugin {name}'s hooks folder has no hooks.json");
            return Err(unsound(pack, why));
        }
        Some(hooks)
    } else {
        None
    };
    let named = |name: &str| {
        let part = parts.iter().find(|(n, _)| n.is(name));
        part.and_then(|(_, p)| folder_if(p))
    };
    let (agents, commands, workflows) = (named("agents"), named("commands"), named("workflows"));
    Ok((name.into(), root, parts, hooks, agents, commands, workflows))
}

// Returns: ``text`` (a SKILL.md's, as it is) after its front matter, all of it without one.
fn after_front(text: &str) -> &str {
    let rest = text
        .strip_prefix("---")
        .and_then(|t| t.split_once("\n---"))
        .and_then(|(_, rest)| rest.split_once('\n'));
    rest.map_or(text, |(_, after)| after)
}

// Returns: A line for hook ``h`` on ``event`` of what in it does not hold up. (As hook_problems.)
fn hook_problem(
    h: Option<&Any<'_>>,
    event: &Any<'_>,
    parts: &Dict<'_>,
    said: &Text,
    prompts: &[String],
    out: &mut Vec<Text>,
) -> PyResult<()> {
    let py = event.py();
    let event: Text = event.extract()?;
    let mut say = |what: &[&dyn AsRef<[u8]>]| {
        let mut line = joined(&[said, &" ", &event, &" hook "]);
        for w in what {
            line.push(w);
        }
        out.push(line);
    };
    let h = h.and_then(as_dict);
    let kind = h.as_ref().map_or(Ok(None), |h| h.get_item("type"))?;
    if let (Some(h), Some(kind)) = (&h, &kind)
        && is(kind, "prompt")
        && prompts.iter().any(|p| event.is(p))
        && !data::text_at(h, "prompt")?.trimmed().is_empty()
    {
        return Ok(());
    }
    let Some(h) = h.filter(|_| kind.is_some_and(|k| is(&k, "command"))) else {
        say(&[&"is not a command"]);
        return Ok(());
    };
    let found = runs(&line_of(&h)?);
    if found.is_empty() {
        say(&[&"runs nothing of the plugin's own"]);
    }
    for rel in found {
        let (top, rest) = rel
            .halves()
            .unwrap_or_else(|| (rel.clone(), Text::default()));
        let base: Option<PathBuf> = parts.get_item(&top)?.map(|b| b.extract()).transpose()?;
        let sound = match base.filter(|_| !rest.is_empty()) {
            Some(base) => {
                let target = files::resolve(py, &files::within(py, &base, &rest)?)?;
                !top.is("agents") && target.is_file() && below(&files::resolve(py, &base)?, &target)
            }
            None => false,
        };
        if !sound {
            say(&[
                &"runs ",
                &rel,
                &", which is not a file of its plugin folders",
            ]);
        }
    }
    Ok(())
}

#[pymodule(submodule, name = "pack_parts")]
pub mod part {
    use super::*;

    // Returns: For each skill of ``rows`` (its name, its folder's path in its source, which of the real folders
    //   ``roots`` that source is): its folder, links followed, and whether its SKILL.md names and describes it.
    // Errors: ValueError, for the pack ``pack``, for one that leads out of its source or has no SKILL.md.
    #[pyfunction]
    fn placed(
        py: Python<'_>,
        pack: &str,
        rows: Vec<(String, String, usize)>,
        roots: Vec<PathBuf>,
    ) -> PyResult<Vec<(PathBuf, bool)>> {
        let mut out = Vec::with_capacity(rows.len());
        for (name, path, root) in rows {
            let root = &roots[root];
            let folder = files::resolve(py, &root.join(&path))?;
            if !folder.starts_with(root) {
                let why = format!("skill {name} leads out of its source ({path})");
                return Err(unsound(pack, why));
            }
            let own = folder.join("SKILL.md");
            if !own.is_file() {
                let why = format!("skill {name} has no SKILL.md at {path}");
                return Err(unsound(pack, why));
            }
            let told = packs::front(py, &own)?.map_or(Ok(false), |fm| packs::is_told(&fm))?;
            out.push((folder, told));
        }
        Ok(out)
    }

    // Returns: Which of the real folders ``roots`` each of ``folders`` is in, its links followed; None for none.
    #[pyfunction]
    fn owners(
        py: Python<'_>,
        roots: Vec<PathBuf>,
        folders: Vec<PathBuf>,
    ) -> PyResult<Vec<Option<usize>>> {
        let owner = |f: PathBuf| {
            let real = files::resolve(py, &f)?;
            Ok(roots.iter().position(|root| below(root, &real)))
        };
        folders.into_iter().map(owner).collect()
    }

    // Returns: What the skill in ``folder`` is given where its SKILL.md does not name and describe it: its name and
    //   description (its own where it has them, else those its first heading and paragraph make), the sha256 of that
    //   file, and its text after its own front matter. None for one that has both, or that nothing can be made for.
    #[pyfunction]
    #[allow(clippy::type_complexity)]
    fn untold<'py>(
        py: Python<'py>,
        folder: PathBuf,
    ) -> PyResult<Option<(Any<'py>, Any<'py>, String, String)>> {
        let raw = files::whole(py, &folder.join("SKILL.md"))?;
        let read = packs::text_of(&raw);
        let own = packs::front_of(py, &read)?.unwrap_or_else(|| PyDict::new(py));
        if packs::is_told(&own)? {
            return Ok(None);
        }
        if let Some((name, description)) = packs::derived(&read) {
            for (key, made) in [("name", name), ("description", description)] {
                if !packs::truthy(&own, key)? {
                    own.set_item(key, made)?;
                }
            }
        }
        if !packs::is_told(&own)? {
            return Ok(None);
        }
        let [name, description] = ["name", "description"].map(|k| own.as_any().get_item(k));
        let text = String::from_utf8_lossy(&raw);
        let sha = crate::hash::hex(&crate::hash::sha256(&raw));
        Ok(Some((name?, description?, sha, after_front(&text).into())))
    }

    // Raises ValueError (``what`` first) for a link anywhere in ``folder``, none followed on the way, that is absolute
    // or leads out of it.
    #[pyfunction]
    fn links_inside(py: Python<'_>, folder: PathBuf, what: &str) -> PyResult<()> {
        let top = files::resolve(py, &folder)?;
        let mut left = vec![top.clone()];
        while let Some(at) = left.pop() {
            // (Folders first, then what else is there: the first link found is the one said. A folder that cannot be
            // read has none, as os.walk passes it over.)
            let (mut folders, mut others) = (Vec::new(), Vec::new());
            for entry in fs::read_dir(&at).into_iter().flatten().flatten() {
                let path = entry.path();
                if path.is_dir() {
                    folders.push(path);
                } else {
                    others.push(path);
                }
            }
            let link = |p: &&PathBuf| p.is_symlink();
            for path in folders.iter().chain(&others).filter(link) {
                let to = fs::read_link(path).map_err(|e| files::raised(py, &e, path))?;
                let real = crate::disk::real(path).map_err(|e| files::raised(py, &e, path))?;
                if to.is_absolute() || !real.starts_with(&top) {
                    let rel = files::shown(py, path.strip_prefix(&top).unwrap_or(path))?;
                    let to = files::shown(py, &to)?;
                    let out = " is a link out of its folder (";
                    let why = joined(&[&what, &": ", &rel, &out, &to, &")"]);
                    return Err(PyValueError::new_err(why));
                }
            }
            left.extend(folders.into_iter().rev().filter(|p| !p.is_symlink()));
        }
        Ok(())
    }

    // Returns: The parts of pack ``pack``'s one plugin, each (its name in the plugin's folder, its folder in ``source``,
    //   links followed): ``named`` ones ("agents", their path), then ``folders`` by their own names.
    // Errors: ValueError for one that is no folder of the source, for a hooks folder without hooks.json, and for hooks
    //   ``settings`` that are no file of it.
    #[pyfunction]
    fn parts(
        py: Python<'_>,
        pack: &str,
        source: PathBuf,
        named: Vec<(String, String)>,
        folders: Vec<String>,
        settings: &str,
    ) -> PyResult<Vec<(Text, PathBuf)>> {
        let root = files::resolve(py, &source)?;
        let hooks = named.iter().find(|(n, _)| n == "hooks").cloned();
        let mut all: Vec<(Text, &str)> = Vec::new();
        all.extend(
            named
                .iter()
                .map(|(n, rel)| (n.as_str().into(), rel.as_str())),
        );
        for f in &folders {
            all.push((files::name(&f.as_str().into())?, f));
        }
        let mut out: Vec<(Text, PathBuf)> = Vec::new();
        for (name, rel) in all {
            let folder = files::resolve(py, &root.join(rel))?;
            if !below(&root, &folder) || !folder.is_dir() {
                let why = format!("plugin folder {rel} is not a folder of its source");
                return Err(unsound(pack, why));
            }
            out.push((name, folder));
        }
        if let Some((_, rel)) = &hooks
            && settings.is_empty()
        {
            let at = out.iter().rfind(|(n, _)| n.is("hooks"));
            if !at.is_some_and(|(_, at)| at.join("hooks.json").is_file()) {
                return Err(unsound(
                    pack,
                    format!("its hooks folder {rel} has no hooks.json"),
                ));
            }
        }
        if !settings.is_empty() {
            let at = files::resolve(py, &root.join(settings))?;
            if !below(&root, &at) || !at.is_file() {
                let why = format!("its hooks settings {settings} is not a file of its source");
                return Err(unsound(pack, why));
            }
        }
        Ok(out)
    }

    // Returns: The agent files ``rels`` of ``source``, links followed.
    // Errors: ValueError, for the pack ``pack``, for those that are no Markdown files of it.
    #[pyfunction]
    fn agent_files(
        py: Python<'_>,
        pack: &str,
        source: PathBuf,
        rels: Vec<String>,
    ) -> PyResult<Vec<PathBuf>> {
        let root = files::resolve(py, &source)?;
        let real = |rel: &String| files::resolve(py, &root.join(rel));
        let out = rels.iter().map(real).collect::<PyResult<Vec<_>>>()?;
        let name = |f: &PathBuf| files::named(f.file_name().unwrap_or_default());
        let bad = |f: &&PathBuf| !below(&root, f) || !f.is_file() || !packs::is_markdown(&name(f));
        let bad: Vec<Text> = out.iter().filter(bad).map(name).collect();
        if bad.is_empty() {
            return Ok(out);
        }
        let bad = list_repr(py, bad)?;
        let why = ["plugin agents ", " are not Markdown files of its source"];
        Err(unsound(pack, joined(&[&why[0], &bad, &why[1]])))
    }

    // Returns: The plugins in folders ``rels`` of ``source`` of the pack ``pack``.
    // Errors: ValueError for one that does not hold up, for two of one name, and for a name in ``waits`` (those whose
    //   hooks run only where some file is) that is none of theirs with hooks.
    #[pyfunction]
    fn plugins(
        py: Python<'_>,
        pack: &str,
        source: PathBuf,
        rels: Vec<String>,
        waits: Vec<String>,
    ) -> PyResult<Vec<Plugin>> {
        let src = files::resolve(py, &source)?;
        let mut out: Vec<Plugin> = Vec::with_capacity(rels.len());
        for rel in &rels {
            out.push(super::plugin(py, pack, &src, rel)?);
        }
        let twice = |(i, p): (usize, &Plugin)| out[..i].iter().any(|o| o.0 == p.0);
        if out.iter().enumerate().any(twice) {
            return Err(unsound(pack, "two of its plugins have one name"));
        }
        let hooked = |name: &String| out.iter().any(|p| p.0 == *name && p.3.is_some());
        let mut odd: Vec<String> = waits.into_iter().filter(|w| !hooked(w)).collect();
        if !odd.is_empty() {
            odd.sort();
            let odd = list_repr(py, odd.into_iter().map(Text::from).collect())?;
            let why = ["pack.hooks_when names ", ", no plugin of it with hooks"];
            return Err(unsound(pack, joined(&[&why[0], &odd, &why[1]])));
        }
        Ok(out)
    }

    #[pyfunction]
    fn hook_line(h: &Bound<'_, PyDict>) -> PyResult<Text> {
        super::line_of(h)
    }

    // Returns: The hooks of a project settings file ``doc`` as a plugin's: each command's path to the project's hooks
    //   folder ``folder`` made one to the plugin's, then ``more`` (event, scripts of that folder).
    #[pyfunction]
    fn project_hooks<'py>(
        py: Python<'py>,
        doc: &Any<'py>,
        folder: &str,
        more: Vec<(String, Vec<String>)>,
    ) -> PyResult<Dict<'py>> {
        let place = crate::pyre::Re::new(
            &format!(
                r"(?:\$\{{CLAUDE_PROJECT_DIR\}}|\$CLAUDE_PROJECT_DIR|/ABSOLUTE/PATH(?:/[\w.-]+)?)/{}/",
                crate::pyre::escaped(folder)
            ),
            "",
        );
        let as_plugin = |h: Any<'py>| -> PyResult<Any<'py>> {
            let Some(own) = as_dict(&h).filter(|h| h.contains("command").unwrap_or(false)) else {
                return Ok(h);
            };
            let said = data::text_at(&own, "command")?.into_pyobject(py)?;
            let (halves, [said]) = crate::pyre::Halves::of([said.as_any()])?;
            let made = place.swap(&said, &format!("{ROOT}/hooks/"));
            let own = own.copy()?;
            own.set_item("command", halves.back(py, &made)?)?;
            Ok(own.into_any())
        };
        let hooks = match as_dict(doc) {
            Some(doc) => data::some(&doc, "hooks")?,
            None => None,
        };
        let out = PyDict::new(py);
        if let Some(hooks) = hooks {
            for item in hooks.call_method0("items")?.try_iter()? {
                let (event, groups): (Any<'py>, Any<'py>) = item?.extract()?;
                let made = PyList::empty(py);
                for g in data::items(&groups)? {
                    let Some(own) = as_dict(&g) else {
                        made.append(g)?;
                        continue;
                    };
                    let hooks = data::items_at(&own, "hooks")?;
                    let hooks: Vec<_> =
                        hooks.into_iter().map(as_plugin).collect::<PyResult<_>>()?;
                    let own = own.copy()?;
                    own.set_item("hooks", hooks)?;
                    made.append(own)?;
                }
                out.set_item(event, made)?;
            }
        }
        for (event, scripts) in more {
            let all = match out.get_item(&event)? {
                Some(all) => all.cast_into::<PyList>()?,
                None => PyList::empty(py),
            };
            for s in scripts {
                let command = format!("bash \"{ROOT}/hooks/{s}\"");
                let hook = data::dict!(py, {"type" => "command", "command" => command});
                all.append(data::dict!(py, {"hooks" => [hook]}))?;
            }
            out.set_item(event, all)?;
        }
        Ok(data::dict!(py, {"hooks" => out}))
    }

    // Has every command hook of ``doc`` (a hooks.json's) run through Haskap's check first, its line given the shell
    // words ``check``, or, on Windows, made by ``wrap`` and run by PowerShell. ``when``: files of the working copy one
    // of which must be there for a hook to do anything.
    #[pyfunction]
    #[pyo3(signature = (doc, when, check, wrap=None))]
    fn check_hooks<'py>(
        doc: &Any<'py>,
        when: Vec<String>,
        check: &str,
        wrap: Option<Any<'py>>,
    ) -> PyResult<()> {
        let py = doc.py();
        let there: Vec<Text> = when
            .iter()
            .map(|f| {
                let at = quoted(&joined(&[&"./", f]));
                joined(&[&"[ -e ", &at, &" ]"])
            })
            .collect();
        let mut first = Text::default();
        for (n, t) in there.iter().enumerate() {
            first.push(if n == 0 { "{ " } else { " || " });
            first.push(t);
        }
        if !first.is_empty() {
            first.push("; } || exit 0; ");
        }
        let hooks = doc.call_method1("get", ("hooks", PyDict::new(py)))?;
        for groups in hooks.call_method0("values")?.try_iter()? {
            let groups = groups?;
            let Ok(groups) = groups.cast::<PyList>() else {
                continue;
            };
            for group in groups {
                let Some(group) = as_dict(&group) else {
                    continue;
                };
                let Some(hooks) = group.get_item("hooks")? else {
                    continue;
                };
                for h in hooks.try_iter()? {
                    let h = h?;
                    let Some(h) = as_dict(&h) else { continue };
                    if !h.get_item("type")?.is_some_and(|k| is(&k, "command")) {
                        continue;
                    }
                    // (The exec form's arguments are in the line the check is shown and runs.)
                    let line = joined(&[&first, &super::line_of(&h)?]);
                    if h.contains("args")? {
                        h.del_item("args")?;
                    }
                    if let Some(wrap) = &wrap {
                        h.set_item("command", wrap.call1((line,))?)?;
                        h.set_item("shell", PyString::intern(py, "powershell"))?;
                    } else {
                        h.set_item("command", joined(&[&check, &" ", &quoted(&line)]))?;
                    }
                }
            }
        }
        Ok(())
    }

    // Returns: A line for each hook in ``doc`` (a hooks.json's) that does not hold up (``said`` names its plugin): a
    //   command that runs a file of the plugin's own folders (``parts``, by name), or a prompt on one of the events
    //   ``prompts``.
    #[pyfunction]
    fn hook_problems(
        doc: &Any<'_>,
        parts: &Bound<'_, PyDict>,
        said: Text,
        prompts: Vec<String>,
    ) -> PyResult<Vec<Text>> {
        let events = match as_dict(doc) {
            Some(doc) => doc.get_item("hooks")?.and_then(|h| as_dict(&h)),
            None => None,
        };
        let Some(events) = events else {
            return Ok(vec![joined(&[&said, &" hooks.json cannot be read"])]);
        };
        let mut out = Vec::new();
        for (event, groups) in events {
            let mut one = |h: Option<&Any<'_>>| {
                super::hook_problem(h, &event, parts, &said, &prompts, &mut out)
            };
            let Ok(groups) = groups.cast_into::<PyList>() else {
                one(None)?;
                continue;
            };
            for group in groups {
                let entries = match as_dict(&group) {
                    Some(group) => group.get_item("hooks")?,
                    None => None,
                };
                match entries.map(|e| e.cast_into::<PyList>()) {
                    Some(Ok(entries)) => {
                        for h in entries {
                            one(Some(&h))?;
                        }
                    }
                    _ => one(None)?,
                }
            }
        }
        Ok(out)
    }
}
