# SPDX-License-Identifier: MIT
"""The way in for the user: modem-switch, through sudo, and what it takes from outside."""
import io
import json
import os
import re
import subprocess
import unittest
from unittest import mock

from fake_at import BASE, IIJ_D
from test_switch import Case, m

KEY = "0123456789abcdef" * 2
GOOD = {"sim": KEY, "label": "IIJmio", "apn": "iijmio.jp", "auth": 2, "user": "u", "password": "p"}


class Words(unittest.TestCase):
    def run_switch(self, *words):
        return subprocess.run([BASE / "modem-switch", *words], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=10).returncode

    def test_only_the_five_words(self):
        for words in ([], ["on", "x"], ["ON"], ["--help"], ["daemon"], ["connect"], [""], ["on\n"], ["on;id"]):
            self.assertEqual(self.run_switch(*words), 2, words)

    def test_sudoers(self):
        rules = [line for line in (BASE / "sudoers-modem").read_text().splitlines() if not line.startswith("#")]
        command = "/usr/lib/gemini/modem-switch "
        self.assertEqual(rules, ["%wheel ALL=(root) NOPASSWD: "
                                 + ", ".join(command + word for word in ("on", "use", "off", "list", "forget"))])


class Entry(Case):
    def main(self, *words, stdin=b""):
        out = io.StringIO()
        with mock.patch.object(m.sys, "stdin", mock.Mock(buffer=io.BytesIO(stdin))), \
                mock.patch.object(m.sys, "stdout", out), mock.patch.object(m.sys, "stderr", io.StringIO()):
            code = m.main(["switch", *words])
        return code, out.getvalue()

    def test_answers_are_one_line_of_json(self):
        for word, result in (("on", "connected"), ("list", "choose"), ("off", "off"), ("forget", "forgotten")):
            code, text = self.main(word)
            self.assertEqual((code, text.count("\n"), json.loads(text)["result"]), (0, 1, result))

    def test_a_failure_is_an_answer_too(self):
        self.off(None)
        code, text = self.main("on")
        self.assertEqual((code, json.loads(text)["reason"]), (0, "no-sim"))

    def test_use(self):
        self.off(IIJ_D)
        choice = json.loads(self.main("list")[1])
        code, text = self.main("use", stdin=json.dumps(GOOD | {"sim": choice["sim"]}).encode())
        self.assertEqual((code, json.loads(text)["operator"]), (0, "IIJmio"))

    def test_use_rejects(self):
        bad = [b"", b"{", b"[]", b"\xff", b'"x"', json.dumps(GOOD | {"label": "x" * 5000}).encode()]
        for key in ("apn", "user", "password"):
            bad += [json.dumps(GOOD | {key: value}).encode()
                    for value in ('a"b', "a\r\nAT+CFUN=1,1", "a\0", "é", "a" * 101, 5, None, ["a"])]
        bad += [json.dumps(GOOD | change).encode() for change in (
            {"apn": ""}, {"apn": " "}, {"auth": 4}, {"auth": "2"}, {"auth": True}, {"auth": None}, {"sim": "../x"},
            {"sim": None}, {"sim": KEY + "\n"}, {"label": "a\x1b[2J"}, {"label": 5}, {"label": "a" * 101})]
        bad += [json.dumps({k: v for k, v in GOOD.items() if k != key}).encode() for key in GOOD]
        for raw in bad:
            code, text = self.main("use", stdin=raw)
            self.assertEqual((code, text, self.at.log), (2, "", []), raw[:80])

    def test_closed_window(self):
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end, "w") as gone, mock.patch.object(m.sys, "stdout", gone):
            self.assertEqual(m.main(["switch", "on"]), 0)
        self.assertEqual([s["apn"] for s in self.config()["sims"].values()], ["rakuten.jp"])
        self.assertEqual(self.state()["state"], "connected")

    def test_the_service_runs_after_on_and_use(self):
        started = mock.Mock()
        with mock.patch.object(m, "enable_daemon", started):
            for word, count in (("list", 0), ("off", 0), ("on", 1)):
                self.main(word)
                self.assertEqual(started.call_count, count, word)
            sim = json.loads(self.main("list")[1])["sim"]
            self.main("use", stdin=json.dumps(GOOD | {"sim": sim}).encode())
        self.assertEqual(started.call_count, 2)

    def test_the_users_path_is_not_used(self):
        text = (BASE / "modem-switch").read_text()
        self.assertLess(text.index("\nPATH=/usr/bin\nexport PATH\n"), text.index("\nexec "))

    def test_the_switch_script_calls_this(self):
        text = (BASE / "modem-switch").read_text()
        self.assertTrue(re.search(r'^exec /usr/bin/python3 -E -s -B /usr/lib/gemini/mt6797-modem\.py switch "\$1"$',
                                  text, re.M))


if __name__ == "__main__":
    unittest.main()
