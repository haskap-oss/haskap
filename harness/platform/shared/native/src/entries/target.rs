// harness/platform/shared/native/src/entries/target.rs
// Purpose: The address of the person's own app a step works on (manifest network.target: app: a
//   scanner, a penetration tester, a page check), from the words the person started it with. A run
//   opens exactly that one address, a private one or this computer's included, so it is never read
//   from what an earlier step or an agent wrote.
//
//   An address is split as Python's urllib.parse.urlsplit splits it, because the rest of Haskap (the
//   way out that lets a run open that one address among it) splits it so: another reading of the same
//   text could name another host.
// Used by: harness/entries/target.py, through harness/platform/shared/native/src/lib.rs.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::sync::LazyLock;

use indexmap::IndexMap;
use ipnet::IpNet;
use regex::Regex;
use serde::Deserialize;
use unicode_normalization::UnicodeNormalization;

// How each entry point of an entry takes the person's app (see takes), by entry id and entry point id.
type Points = IndexMap<String, IndexMap<String, String>>;

// One input of an entry point.
#[derive(Debug, Deserialize)]
pub struct Port {
    name: String,
    kind: String,
    required: bool,
}

// One plan or workflow step: the address it has ("": none), its entry and entry point ("": the
// entry's first), its own words, and whether an agent does it instead.
#[derive(Debug, Deserialize)]
pub struct Step {
    target: String,
    entry: String,
    entry_point: String,
    does: String,
    agent: bool,
}

// One workflow step with the address it has, and the second agent that tries it too.
#[derive(Debug, Deserialize)]
pub struct Opening {
    target: String,
    entry: String,
    entry_point: String,
    race_entry: String,
    race_point: String,
    race_agent: bool,
}

fn regex(pattern: &str) -> Regex {
    // INFALLIBLE: each pattern is one of the constants below, all of which the tests use.
    Regex::new(pattern).expect("a sound pattern")
}

// Returns: ``text`` with the four separators U+001C to U+001F as spaces: Python takes them as white
//   space and a regular expression here does not. (No match holds white space, so none is changed.)
fn plain(text: &str) -> String {
    text.replace(['\x1C', '\x1D', '\x1E', '\x1F'], " ")
}

static URL: LazyLock<Regex> = LazyLock::new(|| regex(r#"(?i)https?://[^\s<>"'`]+"#));
// A line that names it outright. "url:" does too where the entry point needs a target; where it is
// optional, "url:" lines name public pages.
static NAMED: LazyLock<Regex> = LazyLock::new(|| regex(r"(?mi)^\s*target:\s*(\S+)\s*$"));
static URL_LINE: LazyLock<Regex> = LazyLock::new(|| regex(r"(?mi)^\s*url:\s*(\S+)\s*$"));
// An address given without its scheme, as a person writes their own app's.
static BARE: LazyLock<Regex> = LazyLock::new(|| {
    regex(r"(?i)\A(?:localhost|\d{1,3}(?:\.\d{1,3}){3}|\[::1\]):\d{1,5}(?:/\S*)?\z")
});
static IP_FUTURE: LazyLock<Regex> = LazyLock::new(|| regex(r"\Av[a-fA-F0-9]+\..+\z"));

// The networks that are not the public internet (IANA's special-purpose registries, as Python's
// ipaddress has them, with 100.64.0.0/10, which is neither private nor public), and the parts of
// them that are.
static OWN: LazyLock<Vec<IpNet>> = LazyLock::new(|| {
    networks(&[
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "240.0.0.0/4",
        "::1/128",
        "::/128",
        "64:ff9b:1::/48",
        "100::/64",
        "2001::/23",
        "2001:db8::/32",
        "2002::/16",
        "3fff::/20",
        "fc00::/7",
        "fe80::/10",
    ])
});
static PUBLIC_AFTER_ALL: LazyLock<Vec<IpNet>> = LazyLock::new(|| {
    networks(&[
        "192.0.0.9/32",
        "192.0.0.10/32",
        "2001:1::1/128",
        "2001:1::2/128",
        "2001:3::/32",
        "2001:4:112::/48",
        "2001:20::/28",
        "2001:30::/28",
    ])
});

fn networks(all: &[&str]) -> Vec<IpNet> {
    all.iter().filter_map(|n| n.parse().ok()).collect()
}

// Returns: How an entry point with ``inputs`` takes the person's app, where its manifest's network
//   target is ``target`` and it is a skill pack when ``pack``: "required", "optional", or "" (it takes
//   none). A skill pack whose network is a target app takes one in its task, where a run without one
//   has no app to reach.
pub fn takes(target: String, inputs: Vec<Port>, pack: bool) -> Result<String, String> {
    let how = match inputs
        .iter()
        .find(|p| p.name == "target" && p.kind == "task")
    {
        _ if target != "app" => "",
        Some(port) if port.required => "required",
        Some(_) => "optional",
        None if pack => "required",
        None => "",
    };
    Ok(how.to_string())
}

// Returns: ``word`` as an http(s) address with a host and a readable port, or "".
pub fn web(word: String) -> Result<String, String> {
    Ok(as_address(&word).unwrap_or_default())
}

fn as_address(word: &str) -> Option<String> {
    // (Python's white space: Unicode's, and the four separators.)
    let blank = |c: char| c.is_whitespace() || ('\x1C'..='\x1F').contains(&c);
    let mut address = word.trim_matches(blank);
    if !word.ends_with(']') {
        address =
            address.trim_end_matches(['.', ',', ';', ':', '!', '?', ')', ']', '}', '>', '"', '\'']);
    }
    let address = if BARE.is_match(&plain(address)) {
        format!("http://{address}")
    } else {
        address.to_string()
    };
    host(&address).map(|_| address)
}

// Returns: The host of the http(s) address ``url``, in lower case; None when it is not one, has no
//   host, or has a port that is no port (0 included).
fn host(url: &str) -> Option<String> {
    let url: String = url
        .trim_start_matches(|c| c <= ' ')
        .chars()
        .filter(|c| !"\t\r\n".contains(*c))
        .collect();
    let (scheme, rest) = url.split_once(':')?;
    if !["http", "https"]
        .iter()
        .any(|s| scheme.eq_ignore_ascii_case(s))
    {
        return None;
    }
    let place = rest.strip_prefix("//")?.split(['/', '?', '#']).next()?;
    let own = place.rsplit_once('@').map_or(place, |(_, own)| own);
    if place.contains('[') != place.contains(']') || hides_a_separator(place) {
        return None;
    }
    let (name, port) = match own.split_once('[') {
        Some((before, rest)) => {
            let (name, after) = rest.split_once(']').unwrap_or((rest, ""));
            let port = after.strip_prefix(':');
            if !before.is_empty() || (port.is_none() && !after.is_empty()) || !bracketed(name) {
                return None;
            }
            (name, port.unwrap_or(""))
        }
        None => {
            let (name, port) = own.split_once(':').unwrap_or((own, ""));
            if place.contains('[') && !bracketed(name) {
                return None;
            }
            (name, port)
        }
    };
    let readable = port.is_empty()
        || port.bytes().all(|b| b.is_ascii_digit())
            && port.trim_start_matches('0').parse::<u16>().is_ok();
    (readable && !name.is_empty()).then(|| name.to_lowercase())
}

// Returns: Whether ``place`` has a character that becomes one of an address's own separators when it is
//   normalized (NFKC), so that it would name another host than it shows ("℀" is "a/c").
fn hides_a_separator(place: &str) -> bool {
    let shown: String = place.chars().filter(|c| !"@:#?".contains(*c)).collect();
    let read: String = shown.nfkc().collect();
    read != shown && read.contains(['/', '?', '#', '@', ':'])
}

// Returns: Whether ``name`` may stand in brackets: an IPv6 address, or a later version's.
fn bracketed(name: &str) -> bool {
    if name.starts_with('v') {
        IP_FUTURE.is_match(name)
    } else {
        ipv6(name).is_some()
    }
}

// Returns: The IPv6 address ``name`` writes, its zone ("%eth0") left out.
fn ipv6(name: &str) -> Option<Ipv6Addr> {
    match name.split_once('%') {
        Some((_, zone)) if zone.is_empty() || zone.contains('%') => None,
        Some((address, _)) => address.parse().ok(),
        None => name.parse().ok(),
    }
}

// Returns: Whether the address ``url`` is on this computer or a private network.
fn is_own(url: &str) -> bool {
    let Some(host) = host(url) else { return false };
    if host == "localhost" || host.ends_with(".localhost") || host.ends_with(".local") {
        return true;
    }
    let ip = match (host.parse::<Ipv4Addr>(), ipv6(&host)) {
        (Ok(v4), _) => IpAddr::V4(v4),
        (_, Some(v6)) => v6.to_ipv4_mapped().map_or(IpAddr::V6(v6), IpAddr::V4),
        _ => return false,
    };
    OWN.iter().any(|n| n.contains(&ip)) && !PUBLIC_AFTER_ALL.iter().any(|n| n.contains(&ip))
}

// Returns: The address an entry point that takes one as ``how`` (see takes) works on, as ``text`` (the
//   person's words) names it, or "": its "target:" line; where it needs one, else its "url:" line,
//   else an address on this computer or a private network, else the first address.
pub fn address(how: String, text: String) -> Result<String, String> {
    Ok(named_in(&how, &text))
}

fn named_in(how: &str, text: &str) -> String {
    if how.is_empty() {
        return String::new();
    }
    let text = plain(text);
    let read = |line: &Regex| -> Vec<String> {
        line.captures_iter(&text)
            .filter_map(|c| {
                c.iter()
                    .last()
                    .flatten()
                    .and_then(|word| as_address(word.as_str()))
            })
            .collect()
    };
    let named = read(&NAMED).into_iter().next();
    if named.is_some() || how == "optional" {
        return named.unwrap_or_default();
    }
    let found = read(&URL);
    let own = found.iter().find(|a| is_own(a)).cloned();
    read(&URL_LINE)
        .into_iter()
        .next()
        .or(own)
        .or(found.into_iter().next())
        .unwrap_or_default()
}

// Returns: The address ``step`` works on, or "": the one it has, else as its own words name it, else as
//   ``goal`` does (the person's own words of what the plan is for).
pub fn of_step(step: Step, goal: String, points: Points) -> Result<String, String> {
    Ok(address_of(&step, &goal, &points))
}

fn address_of(step: &Step, goal: &str, points: &Points) -> String {
    if !step.target.is_empty() {
        return as_address(&step.target).unwrap_or_default();
    }
    if step.agent {
        return String::new();
    }
    let how = how(points, &step.entry, &step.entry_point);
    let own = named_in(how, &step.does);
    if own.is_empty() {
        named_in(how, goal)
    } else {
        own
    }
}

// Returns: How entry point ``point`` ("": the first) of ``entry`` takes the person's app; "" for one
//   the catalog does not have.
fn how<'a>(points: &'a Points, entry: &str, point: &str) -> &'a str {
    let of = points.get(entry);
    let how = if point.is_empty() {
        of.and_then(|p| p.values().next())
    } else {
        of.and_then(|p| p.get(point))
    };
    how.map_or("", String::as_str)
}

// Returns: For each of ``steps``, the address to put on it: the one its own words, else ``words`` (the
//   person's), name; "" for a step that has one, and where there is none.
pub fn fill(steps: Vec<Step>, words: String, points: Points) -> Result<Vec<String>, String> {
    let found = |s: &Step| {
        if s.target.is_empty() {
            address_of(s, &words, &points)
        } else {
            String::new()
        }
    };
    Ok(steps.iter().map(found).collect())
}

// Returns: The addresses ``steps`` open, by the entry that does, a second agent that tries one of them
//   included: {entry id: [address]}.
pub fn opened(
    steps: Vec<Opening>,
    points: Points,
) -> Result<IndexMap<String, Vec<String>>, String> {
    let mut out: IndexMap<String, Vec<String>> = IndexMap::new();
    for step in steps.iter().filter(|s| !s.target.is_empty()) {
        let second = if step.race_agent {
            ""
        } else {
            step.race_entry.as_str()
        };
        for (entry, point) in [
            (step.entry.as_str(), &step.entry_point),
            (second, &step.race_point),
        ] {
            let words = format!("target: {}", step.target);
            if entry.is_empty() || named_in(how(&points, entry, point), &words).is_empty() {
                continue;
            }
            let opens = out.entry(entry.to_string()).or_default();
            if !opens.contains(&step.target) {
                opens.push(step.target.clone());
            }
        }
    }
    Ok(out)
}

// Returns: The "target" input of a run whose entry point takes one as ``how`` (see takes): the address
//   ``given`` alone where the step's words ``text`` have an input of their own (``alone``), else with
//   those words after it; those words alone when it needs a target and has no address (Strix reads
//   "target: ." as the working copy); "" for no such input.
pub fn note(how: String, given: String, text: String, alone: bool) -> Result<String, String> {
    let given = as_address(&given).unwrap_or_default();
    if how.is_empty() || (given.is_empty() && (how == "optional" || alone)) {
        return Ok(String::new());
    }
    let after = if alone { "" } else { text.as_str() };
    let parts: Vec<&str> = [given.as_str(), after]
        .into_iter()
        .filter(|p| !p.is_empty())
        .collect();
    Ok(parts.join("\n") + "\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_host_is_read_as_python_reads_it() {
        for (url, name) in [
            ("http://u:p@App.Example.com:80/x", "app.example.com"),
            ("HTTPS://[FE80::1%eth0]:1", "fe80::1%eth0"),
            ("http://999.1.1.1", "999.1.1.1"),
            ("http://a_b.example.com:000080", "a_b.example.com"),
            ("ht\ttp://a\n.b", "a.b"),
        ] {
            assert_eq!(host(url).as_deref(), Some(name), "{url}");
        }
        for url in [
            "ftp://a",
            "http:/a",
            "http://",
            "http://a:x",
            "http://a:65536",
            "http://[::1",
            "http://[127.0.0.1]",
            "http://a[::1]",
            "http://[::1]b",
            "http://ex\u{2100}mple.com",
            "http://[x]@a",
        ] {
            assert_eq!(host(url), None, "{url}");
        }
    }

    #[test]
    fn port_0_is_no_port() {
        assert_eq!(host("http://localhost:0"), None);
    }

    #[test]
    fn own_addresses_are_told_from_public_ones() {
        for url in [
            "http://localhost",
            "http://my.local",
            "http://10.0.0.1",
            "http://100.64.0.1",
            "http://[::1]",
            "http://[::ffff:192.168.0.1]",
            "http://[fd00::1]",
            "http://192.0.0.8",
        ] {
            assert!(is_own(url), "{url}");
        }
        for url in [
            "http://8.8.8.8",
            "http://192.0.0.9",
            "http://[2606:4700::1]",
            "http://example.com",
            "http://1.2.3",
        ] {
            assert!(!is_own(url), "{url}");
        }
    }

    #[test]
    fn the_target_line_comes_first_and_only_it_counts_where_a_target_is_optional() {
        let words = "Look at https://example.com, then localhost.\nurl: https://example.org\nTarget: localhost:3000/a.";
        assert_eq!(named_in("required", words), "http://localhost:3000/a");
        assert_eq!(named_in("optional", "url: https://example.org"), "");
        assert_eq!(
            named_in("required", "https://example.com and http://10.0.0.2:8/"),
            "http://10.0.0.2:8/"
        );
        assert_eq!(named_in("", words), "");
    }
}
