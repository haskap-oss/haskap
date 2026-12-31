// harness/platform/shared/native/src/url.rs
// Purpose: An address split into its parts as Python's urllib.parse.urlsplit splits it, because the rest of Haskap
//   (the proxy, the browser, the sandbox) reads the same address with that.
// Used by: entries/target.rs, runtime/browser_relay.rs.

use std::net::Ipv6Addr;
use std::sync::LazyLock;

use regex::Regex;
use unicode_normalization::UnicodeNormalization;

static IP_FUTURE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\Av[a-fA-F0-9]+\..+\z").expect("a pattern of this file"));

// An address's parts, "" for one it does not have.
#[derive(Debug, Default, PartialEq)]
pub struct Split {
    pub scheme: String,
    pub place: String,
    pub path: String,
    pub query: String,
    pub fragment: String,
}

impl Split {
    // Returns: The host as Python's ``hostname`` gives it (lower case, a zone as written), "" for none.
    pub fn host(&self) -> String {
        let (name, _) = self.host_and_port();
        match name.split_once('%') {
            Some((name, zone)) => format!("{}%{zone}", name.to_lowercase()),
            None => name.to_lowercase(),
        }
    }

    // Returns: The port, None without one. Errors: (), for one that is no port.
    pub fn port(&self) -> Result<Option<u16>, ()> {
        let (_, port) = self.host_and_port();
        if port.is_empty() {
            return Ok(None);
        }
        if !port.bytes().all(|b| b.is_ascii_digit()) {
            return Err(());
        }
        let digits = port.trim_start_matches('0');
        if digits.is_empty() {
            return Ok(Some(0));
        }
        digits.parse().map(Some).map_err(|_| ())
    }

    fn host_and_port(&self) -> (&str, &str) {
        let own = self
            .place
            .rsplit_once('@')
            .map_or(&*self.place, |(_, own)| own);
        match own.split_once('[') {
            Some((_, rest)) => {
                let (name, after) = rest.split_once(']').unwrap_or((rest, ""));
                (name, after.split_once(':').map_or("", |(_, port)| port))
            }
            None => own.split_once(':').unwrap_or((own, "")),
        }
    }
}

// Returns: The parts of the address ``url``, or None for one that cannot be read.
pub fn split(url: &str) -> Option<Split> {
    let url: String = url
        .trim_start_matches(|c| c <= ' ')
        .chars()
        .filter(|c| !"\t\r\n".contains(*c))
        .collect();
    let mut rest = &*url;
    let mut out = Split::default();
    if let Some((scheme, after)) = url.split_once(':')
        && scheme.starts_with(|c: char| c.is_ascii_alphabetic())
        && scheme
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"+-.".contains(&b))
    {
        (out.scheme, rest) = (scheme.to_ascii_lowercase(), after);
    }
    if let Some(after) = rest.strip_prefix("//") {
        let end = after.find(['/', '?', '#']).unwrap_or(after.len());
        let place;
        (place, rest) = after.split_at(end);
        if place.contains('[') != place.contains(']')
            || (place.contains('[') && !brackets_are_right(place))
            || hides_a_separator(place)
        {
            return None;
        }
        out.place = place.into();
    }
    if let Some((before, fragment)) = rest.split_once('#') {
        (rest, out.fragment) = (before, fragment.into());
    }
    if let Some((before, query)) = rest.split_once('?') {
        (rest, out.query) = (before, query.into());
    }
    out.path = rest.into();
    Some(out)
}

// Returns: Whether the brackets of ``place`` hold a host that may stand in them, with nothing before them and
//   only a port after.
fn brackets_are_right(place: &str) -> bool {
    let own = place.rsplit_once('@').map_or(place, |(_, own)| own);
    match own.split_once('[') {
        Some((before, rest)) => {
            let (name, after) = rest.split_once(']').unwrap_or((rest, ""));
            before.is_empty() && (after.is_empty() || after.starts_with(':')) && bracketed(name)
        }
        None => bracketed(own.split_once(':').map_or(own, |(name, _)| name)),
    }
}

// Returns: Whether ``place`` has a character that becomes one of an address's own separators when it is
//   normalized (NFKC), so that it would name another host than it shows ("℀" is "a/c").
pub fn hides_a_separator(place: &str) -> bool {
    if place.is_ascii() {
        return false;
    }
    let shown: String = place.chars().filter(|c| !"@:#?".contains(*c)).collect();
    let read: String = shown.nfkc().collect();
    read != shown && read.contains(['/', '?', '#', '@', ':'])
}

// Returns: Whether ``name`` may stand in brackets: an IPv6 address, or a later version's.
pub fn bracketed(name: &str) -> bool {
    if name.starts_with('v') {
        IP_FUTURE.is_match(name)
    } else {
        ipv6(name).is_some()
    }
}

// Returns: The IPv6 address ``name`` writes, its zone ("%eth0") left out.
pub fn ipv6(name: &str) -> Option<Ipv6Addr> {
    match name.split_once('%') {
        Some((_, zone)) if zone.is_empty() || zone.contains('%') => None,
        Some((address, _)) => address.parse().ok(),
        None => name.parse().ok(),
    }
}
