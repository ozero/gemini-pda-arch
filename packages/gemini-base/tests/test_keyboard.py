# SPDX-License-Identifier: MIT
"""That the Japanese keyboard types what is printed on its keys, without kana."""
import re
import unittest

from fake_at import BASE

SYMBOLS = (BASE / "gemini-jp.xkb").read_text()
PKGBUILD = (BASE / "PKGBUILD").read_text()
KEYS = {name: [level.strip() for level in levels.split(",")]
        for name, levels in re.findall(r"^\s*key <(\w+)>\s*\{ \[(.*?)\] \};", SYMBOLS, re.M)}
NAMES = dict(zip(
    "exclam quotedbl numbersign dollar percent ampersand apostrophe parenleft parenright asterisk plus comma minus "
    "period slash colon semicolon less equal greater question at bracketleft backslash bracketright asciicircum "
    "underscore grave braceleft bar braceright asciitilde yen".split(),
    "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~¥"))


def row(prefix, first, count, level):
    keys = [KEYS[f"{prefix}{n:02}"] for n in range(first, first + count)]
    return "".join(NAMES.get(k[level], k[level]) if len(k) > level and k[level] in NAMES or
                   len(k) > level and len(k[level]) == 1 else " " for k in keys)


class Japanese(unittest.TestCase):
    def test_the_printed_characters(self):
        self.assertEqual([row("AE", 1, 10, n) for n in range(4)],
                         ["1234567890", "!\"#$%&'()~", "|`\\¥<>[]  ", "      {}  "])
        self.assertEqual([row("AD", 1, 10, n) for n in range(3)], ["qwertyuiop", "QWERTYUIOP", "     / =  "])
        self.assertEqual([row("AC", 1, 9, n) for n in range(3)], ["asdfghjkl", "ASDFGHJKL", "     _@?;"])
        self.assertEqual([row("AB", 1, 9, n) for n in range(3)], ["zxcvbnm,.", "ZXCVBNM-+", "^        "])
        self.assertEqual(KEYS["AC11"][:2], ["colon", "asterisk"])

    def test_every_ascii_character_can_be_typed(self):
        typed = {NAMES.get(level, level) for key in KEYS.values() for level in key}
        self.assertEqual({chr(c) for c in range(0x21, 0x7F)} - typed, set())

    def test_no_kana_and_one_group(self):
        self.assertNotIn("kana_", SYMBOLS)
        self.assertNotIn("Group2", SYMBOLS)

    def test_the_package_puts_it_in_place_of_the_kana_layout(self):
        self.assertIn("gemini-jp.xkb", PKGBUILD[:PKGBUILD.index("build()")])
        self.assertIn('s/^xkb_symbols "jp" /xkb_symbols "jp_kana" /', PKGBUILD)


if __name__ == "__main__":
    unittest.main()
