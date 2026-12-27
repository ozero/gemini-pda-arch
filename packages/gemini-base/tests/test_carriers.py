# SPDX-License-Identifier: MIT
"""The bundled carrier list and how a SIM's connection is chosen from it."""
import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import modem_carriers  # noqa: E402

C = modem_carriers.Carriers.load(BASE)


def apn(profile):
    return profile["apn"] if profile else None


class Decide(unittest.TestCase):
    def test_single_candidate_is_decided(self):
        chosen, all_ = C.decide("44011", "", "Rakuten")
        self.assertEqual((apn(chosen), chosen["auth"], len(all_)), ("rakuten.jp", 0, 1))

    def test_povo_by_gid1(self):
        self.assertEqual(apn(C.decide("44051", "26FF", "")[0]), "povo.jp")
        self.assertEqual(apn(C.decide("44054", "26", "")[0]), "povo.jp")

    def test_a_short_gid1_is_padded(self):
        self.assertIsNone(C.decide("44020", "", "")[0])
        self.assertEqual(C.decide("44020", "48", "")[0]["label"], "LINEMO")

    def test_linemo_and_ymobile_share_an_apn_but_not_a_login(self):
        a, b = C.decide("44020", "48ffff", "")[0], C.decide("44020", "16FFFF", "")[0]
        self.assertEqual((a["label"], b["label"]), ("LINEMO", "Y!mobile"))
        self.assertNotEqual(a["user"], b["user"])

    def test_docomo_is_only_put_first(self):
        for gid1 in ("00FFFF", "01FFFF"):
            chosen, all_ = C.decide("44010", gid1, "")
            self.assertIsNone(chosen)
            self.assertEqual(all_[0]["apn"], "spmode.ne.jp")
            self.assertEqual(len(all_), 21)

    def test_au_is_only_put_first(self):
        chosen, all_ = C.decide("44051", "10", "")
        self.assertIsNone(chosen)
        self.assertTrue(all(p["label"].startswith("au ") for p in all_[:4]))
        self.assertEqual(len(all_), 14)

    def test_spn_sorts_only(self):
        chosen, all_ = C.decide("44010", "", "IIJ")
        self.assertIsNone(chosen)
        self.assertEqual(all_[0]["apn"], "iijmio.jp")
        self.assertEqual(len(all_), 21)

    def test_iijmio_types(self):
        for plmn in ("44003", "44010", "44051"):
            found = [(p["apn"], p["auth"]) for p in C.decide(plmn, "", "")[1]]
            self.assertIn(("iijmio.jp", 3), found, plmn)

    def test_unknown_operator(self):
        self.assertEqual(C.decide("99999", "", ""), (None, []))

    def test_candidates_are_copies(self):
        C.decide("44011", "", "")[1][0]["apn"] = "changed"
        self.assertEqual(apn(C.decide("44011", "", "")[0]), "rakuten.jp")


class Plmn(unittest.TestCase):
    def test_digits_from_the_sim(self):
        self.assertEqual(C.plmn("440110", 2), "44011")
        self.assertEqual(C.plmn("310260", 3), "310260")

    def test_digits_from_the_list(self):
        self.assertEqual(C.plmn("440110", None), "44011")
        self.assertEqual(C.plmn("310260", None), "310260")

    def test_unknown_operator_has_five_digits(self):
        self.assertEqual(C.plmn("999991", None), "99999")


class Data(unittest.TestCase):
    def test_japan_is_complete(self):
        count = {p: len(rows) for p, rows in C.data.items() if p[:3] in ("440", "441")}
        self.assertEqual(count, {"44003": 2, "44010": 21, "44011": 1, "44013": 2, "44020": 9, "44051": 14})

    def test_japanese_operators_have_ascii_names(self):
        for plmn, rows in C.data.items():
            if plmn[:3] in ("440", "441"):
                self.assertTrue(all(row[0].isascii() for row in rows), plmn)

    def test_values_fit_the_modem(self):
        for plmn, rows in C.data.items():
            self.assertRegex(plmn, r"^\d{5,6}$")
            for label, apn_, auth, user, password in rows:
                self.assertTrue(label.strip() and apn_, plmn)
                self.assertIn(auth, (0, 1, 2, 3))
                self.assertLessEqual(max(map(len, (apn_, user, password))), 100)
                text = apn_ + user + password
                self.assertTrue(text.isascii() and text.isprintable() and '"' not in text, (plmn, label))


if __name__ == "__main__":
    unittest.main()
