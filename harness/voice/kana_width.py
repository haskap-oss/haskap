# harness/voice/kana_width.py
# Purpose: The two conversions of mojimoji (Apache-2.0) that misaki's Japanese reader (cutlet) makes after NFKC normalization, written with jaconv (MIT), so Japanese is read alike on every computer the speech engine runs on (mojimoji 0.0.13 has no wheel for Linux on ARM).
# Used by: harness.voice.speech_driver (copied beside it into the confined speech driver's
#   folder as mojimoji.py, where misaki.cutlet imports it), tests/voice/test_voice_japanese.py.
#
# Checked against mojimoji 0.0.13 for every character of the Basic Multilingual Plane after NFKC
# (tests/voice/test_voice_japanese.py keeps the cases that differ from jaconv alone): mojimoji's
# zen_to_han also writes three curly quotes as ASCII, which jaconv leaves.

from __future__ import annotations

# What mojimoji's zen_to_han (ascii=True) writes that jaconv's z2h does not.
_QUOTES = str.maketrans({"‘": "`", "’": "'", "”": '"'})


# Returns: text with full-width letters, digits and symbols half-width (kana as they are when
#   kana is False), as mojimoji.zen_to_han.
def zen_to_han(text: str, kana: bool = True, digit: bool = True, ascii: bool = True) -> str:
    import jaconv  # (beside misaki's reader in the speech driver)

    out = jaconv.z2h(text, kana=kana, digit=digit, ascii=ascii)
    return out.translate(_QUOTES) if ascii else out


# Returns: text with half-width kana full-width (digits and ASCII as they are when False), as
#   mojimoji.han_to_zen.
def han_to_zen(text: str, kana: bool = True, digit: bool = True, ascii: bool = True) -> str:
    import jaconv  # (beside misaki's reader in the speech driver)

    return jaconv.h2z(text, kana=kana, digit=digit, ascii=ascii)
