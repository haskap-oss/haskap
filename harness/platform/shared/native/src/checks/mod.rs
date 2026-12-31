// harness/platform/shared/native/src/checks/mod.rs
// Purpose: The parts of harness/checks that are in Rust.
// Used by: lib.rs.

pub mod deps;
pub mod efficacy;
pub mod environment;
pub mod gate;
pub mod quotes;
pub mod secrets;
pub mod version_ranges;

use crate::pyre::is_digit;

// Returns: ``digits`` (as \d+ found them: of any script) as ASCII ones, without zeros before them.
pub fn plain_digits(digits: &str) -> String {
    let one = |c: char| match c.to_digit(10) {
        Some(_) => c,
        None => {
            // (Every script's digits stand together, from its 0 to its 9.)
            let before = (1..10u8).filter_map(|back| char::from_u32(c as u32 - u32::from(back)));
            char::from(b'0' + before.take_while(|z| is_digit(*z)).count() as u8)
        }
    };
    let all: String = digits.chars().map(one).collect();
    match all.trim_start_matches('0') {
        "" => "0".into(),
        some => some.into(),
    }
}

// Returns: The whole number ``digits`` (see plain_digits) say, the largest there is for one that is larger still.
pub fn whole(digits: &str) -> usize {
    plain_digits(digits).parse().unwrap_or(usize::MAX)
}
