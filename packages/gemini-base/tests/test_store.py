# SPDX-License-Identifier: MIT
"""The saved 4G settings of each SIM. Every number here is made up."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from modem_store import (StoreError, forget, last_label, load, recall, remember, save,  # noqa: E402
                         sim_key, take_legacy)

V1 = {"apn": "rakuten.jp", "auth": 0, "user": "", "password": "", "erat": "3,4", "auto": True}
RAKUTEN = {"label": "Rakuten", "apn": "rakuten.jp", "auth": 0, "user": "", "password": ""}
IIJ = {"label": "IIJmio (type D)", "apn": "iijmio.jp", "auth": 2, "user": "u", "password": "p"}
SIM_A, SIM_B = "98180000000000000010", "98180000000000000020"


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.p = Path(self.dir.name) / "gemini" / "modem.json"
        self.p.parent.mkdir()

    def write(self, value):
        self.p.write_text(json.dumps(value))

    def test_missing_file_is_off(self):
        data = load(self.p)
        self.assertFalse(data["auto"])
        self.assertEqual((data["sims"], last_label(data)), ({}, ""))

    def test_v1_is_kept_aside(self):
        self.write(V1)
        data = load(self.p)
        self.assertEqual((data["version"], data["auto"], data["sims"], data["legacy"]["apn"]),
                         (2, True, {}, "rakuten.jp"))

    def test_v1_that_was_off_stays_off(self):
        self.write(V1 | {"auto": False})
        self.assertFalse(load(self.p)["auto"])

    def test_legacy_needs_a_matching_candidate(self):
        self.write(V1)
        data = load(self.p)
        self.assertIsNone(take_legacy(data, [IIJ]))
        self.assertEqual(take_legacy(data, [IIJ, RAKUTEN]), RAKUTEN)
        self.assertIn("legacy", data)

    def test_legacy_keeps_its_own_login(self):
        self.write(V1 | {"apn": "iijmio.jp", "auth": 1, "user": "own", "password": "pw"})
        taken = take_legacy(load(self.p), [IIJ])
        self.assertEqual(taken, {"label": "IIJmio (type D)", "apn": "iijmio.jp", "auth": 1,
                                 "user": "own", "password": "pw"})

    def test_remember_ends_the_legacy_settings(self):
        self.write(V1)
        data = load(self.p)
        remember(data, sim_key(data, SIM_A), RAKUTEN, "3,4")
        self.assertNotIn("legacy", data)
        self.assertIsNone(take_legacy(data, [RAKUTEN]))

    def test_another_sim_does_not_end_unrelated_legacy_settings(self):
        self.write(V1)
        data = load(self.p)
        remember(data, sim_key(data, SIM_A), IIJ, "3,4")
        self.assertEqual(data["legacy"]["apn"], "rakuten.jp")

    def test_damaged_file_is_not_replaced(self):
        for raw in (b"", b"{", b"[]", b'{"version": 3}', b'{"version": 2, "sims": []}', b"\xff\xfe",
                    b'{"version": 2, "auto": true, "salt": "", "last": "", "sims": {}}',
                    b'{"version": 2, "auto": true, "salt": "00", "last": "", "sims": {"a": {"apn": 1}}}',
                    b'{"version": 2, "auto": true, "salt": "00", "last": "", "sims": {"a": {"apn": "x"}}}',
                    b'{"version": 2, "auto": true, "salt": "00", "last": "", "sims": {"a": {"label": "x", '
                    b'"apn": "x", "auth": true, "user": "", "password": ""}}}',
                    b'{"apn": 5}'):
            self.p.write_bytes(raw)
            with self.assertRaises(StoreError, msg=raw):
                load(self.p)
            self.assertEqual(self.p.read_bytes(), raw)

    def test_two_sims(self):
        data = load(self.p)
        a, b = sim_key(data, SIM_A), sim_key(data, SIM_B)
        remember(data, a, RAKUTEN, "3,4")
        save(self.p, data)
        data = load(self.p)
        self.assertEqual(sim_key(data, SIM_A), a)
        self.assertEqual(recall(data, a)["apn"], "rakuten.jp")
        self.assertEqual(recall(data, a)["erat"], "3,4")
        self.assertIsNone(recall(data, b))
        self.assertEqual(last_label(data), "Rakuten")
        remember(data, b, IIJ, "3,4")
        self.assertEqual(last_label(data), "IIJmio (type D)")

    def test_forget(self):
        data = load(self.p)
        key = sim_key(data, SIM_A)
        remember(data, key, RAKUTEN, "3,4")
        self.assertTrue(forget(data, key))
        self.assertFalse(forget(data, key))
        self.assertIsNone(recall(data, key))
        self.assertEqual(last_label(data), "")

    def test_file_is_private_and_without_the_iccid(self):
        data = load(self.p)
        remember(data, sim_key(data, SIM_A), RAKUTEN, "3,4")
        save(self.p, data)
        self.assertEqual(self.p.stat().st_mode & 0o777, 0o600)
        text = self.p.read_text()
        self.assertNotIn(SIM_A, text)
        self.assertNotIn("8981", text.replace(data["salt"], "").replace(data["last"], ""))
        self.assertEqual([f.name for f in self.p.parent.iterdir()], ["modem.json"])

    def test_same_sim_differs_between_devices(self):
        other = load(self.p.with_name("other.json"))
        self.assertNotEqual(sim_key(load(self.p), SIM_A), sim_key(other, SIM_A))


if __name__ == "__main__":
    unittest.main()
