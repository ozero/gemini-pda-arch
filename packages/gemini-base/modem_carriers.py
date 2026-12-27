# SPDX-License-Identifier: MIT
"""Which 4G connection fits a SIM, from the bundled public list.

carriers.json has the connections of each operator (card/update-carriers.py writes it), and
carrier-hints.json says which of them the group identifier (GID1) on a SIM stands for.
Nothing here talks to the modem.
"""
import json
from pathlib import Path

FIELDS = ("label", "apn", "auth", "user", "password")


class Carriers:
    def __init__(self, data: dict, hints: list):
        self.data = data
        self.hints = hints

    @classmethod
    def load(cls, directory: Path) -> "Carriers":
        def read(name):
            return json.loads((Path(directory) / name).read_text(encoding="utf-8"))
        return cls(read("carriers.json")["carriers"], read("carrier-hints.json")["gid1"])

    def plmn(self, imsi_prefix: str, mnc_digits: int | None) -> str:
        """The operator code at the start of an IMSI. The SIM often says how long it is;
        if not, the length the list knows, and five digits before six."""
        if mnc_digits in (2, 3):
            return imsi_prefix[:3 + mnc_digits]
        known = self.data.keys() | {plmn for hint in self.hints for plmn in hint["plmn"]}
        if imsi_prefix[:5] not in known and imsi_prefix[:6] in known:
            return imsi_prefix[:6]
        return imsi_prefix[:5]

    def decide(self, plmn: str, gid1: str, spn: str) -> tuple[dict | None, list[dict]]:
        """(the connection, when only one fits, else None; all of them, likely ones first)"""
        def fits(hint):
            size = len(hint["prefix"])
            return plmn in hint["plmn"] and gid1 and gid1.upper().ljust(size, "F")[:size] == hint["prefix"]

        first, certain = [], []
        for hint in filter(fits, self.hints):
            rows = [row for row in self.data[hint["list"]] if row[0] in hint["labels"]]
            first += rows
            if hint["auto"]:
                certain += rows

        def named(row):
            a, b = row[0].casefold(), spn.casefold()
            return bool(b) and (a.startswith(b) or b.startswith(a))

        rest = [row for row in self.data.get(plmn, []) if row not in first]
        rows = first + sorted(rest, key=lambda row: not named(row))
        for options in (certain, rows):
            if len({tuple(row[1:]) for row in options}) == 1:
                return dict(zip(FIELDS, options[0])), [dict(zip(FIELDS, row)) for row in rows]
        return None, [dict(zip(FIELDS, row)) for row in rows]
