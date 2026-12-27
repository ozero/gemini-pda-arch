#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Write packages/gemini-base/carriers.json from Android's public carrier data.

usage: card/update-carriers.py [--from DIR]
  Without --from, the pinned files are downloaded. DIR holds the same files as lineage.xml,
  aosp.xml and carrier_list.textpb. Run by hand when the pins below change; no build runs it.

The list is a derived work of Apache-2.0 files; see packages/gemini-base/carriers.LICENSE.
"""
import argparse
import base64
import hashlib
import io
import json
import re
import urllib.request
import xml.etree.ElementTree as ElementTree
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "packages" / "gemini-base"
GOOGLE = "https://android.googlesource.com/"
SOURCES = {
    "lineage.xml": {
        "url": "https://raw.githubusercontent.com/LineageOS/android_vendor_lineage/"
               "3d683b1cdc0c76722069693d8d5e73d31004edf6/prebuilt/common/etc/apns-conf.xml",
        "sha256": "1a3e233a34b35781e16b989ae9754d2849e1cb77111d69b8552f010e88c4a61b"},
    "aosp.xml": {
        "url": GOOGLE + "device/sample/+/73f904fbeb872f5675cb5f18cd9dfb15856425a6/"
               "etc/apns-full-conf.xml?format=TEXT",
        "sha256": "9e44015793ec01d0773123103dca19b181fbc5fdd43cfc1b1d5cfacbda622726"},
    "carrier_list.textpb": {
        "url": GOOGLE + "platform/packages/providers/TelephonyProvider/+/"
               "bca387f553a4493c88e24455172225fd1049c91f/assets/latest_carrier_id/"
               "carrier_list.textpb?format=TEXT",
        "sha256": "a6a8cc44afb9ad091bda816da98e546c0d8eac86851ee28656ee6802e5ca0825"},
}
# The Gemini's terminal has no font for these.
NO_FONT = re.compile("[\u3000-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]")


def fetch(name, directory):
    source = SOURCES[name]
    if directory:
        data = (directory / name).read_bytes()
    else:
        with urllib.request.urlopen(source["url"], timeout=60) as reply:
            data = reply.read()
        if source["url"].endswith("?format=TEXT"):
            data = base64.b64decode(data)
    if hashlib.sha256(data).hexdigest() != source["sha256"]:
        raise SystemExit(f"{name} is not the pinned file")
    return data


def entries(xml):
    """(plmn, name, apn, auth, user, password) of each data connection."""
    for element in ElementTree.parse(io.BytesIO(xml)).getroot().iter("apn"):
        a = {key: value.strip() for key, value in element.attrib.items()}
        if a.get("type") and "default" not in a["type"].split(","):
            continue
        if not a.get("mcc") or not a.get("mnc") or not a.get("apn") or a.get("carrier_enabled") == "false":
            continue
        user = a.get("user", "")
        auth = int(a.get("authtype") or -1)
        if auth == -1:
            auth = 3 if user else 0
        yield a["mcc"] + a["mnc"], a.get("carrier", ""), a["apn"], auth, user, a.get("password", "")


def label(plmn, name, apn, names):
    name = names.get(name, name)
    if plmn[:3] in ("440", "441") and not name.isascii():
        raise SystemExit(f"{plmn} {name}: add an ASCII name to carrier-hints.json")
    return apn if not name or NO_FONT.search(name) else name


def merge(lineage, aosp, names):
    seen, rows = set(), []
    for row in entries(lineage):
        if (key := (row[0], row[1], row[2], row[4], row[5])) not in seen:
            seen.add(key)
            rows.append(row)
    known = {(row[0], row[2].lower(), row[4]) for row in rows}
    for row in entries(aosp):
        key = (row[0], row[1], row[2], row[4], row[5])
        if (row[0], row[2].lower(), row[4]) not in known and key not in seen:
            seen.add(key)
            rows.append(row)
    carriers = {}
    for plmn, name, apn, auth, user, password in rows:
        new = [label(plmn, name, apn, names), apn, auth, user, password]
        if new not in carriers.setdefault(plmn, []):
            carriers[plmn].append(new)
    return dict(sorted(carriers.items()))


def check_hints(hints, carriers, carrier_list):
    """Each GID1 rule is in Android's list, and names connections that this list has."""
    rules = set()
    for block in re.findall(r"carrier_attribute \{(.*?)\n  \}", carrier_list, re.S):
        for plmn in re.findall(r'mccmnc_tuple: "(\d+)"', block):
            rules.update((plmn, gid.upper()) for gid in re.findall(r'gid1: "([^"]*)"', block))
    for hint in hints["gid1"]:
        for plmn in hint["plmn"]:
            if (plmn, hint["prefix"]) not in rules:
                raise SystemExit(f"{plmn} {hint['prefix']}: not in carrier_list.textpb")
        missing = set(hint["labels"]) - {row[0] for row in carriers[hint["list"]]}
        if missing:
            raise SystemExit(f"{hint['list']}: no connection named {missing}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="directory", type=Path)
    directory = parser.parse_args().directory
    files = {name: fetch(name, directory) for name in SOURCES}
    hints = json.loads((OUT / "carrier-hints.json").read_text(encoding="utf-8"))
    carriers = merge(files["lineage.xml"], files["aosp.xml"], hints["names"])
    check_hints(hints, carriers, files["carrier_list.textpb"].decode("utf-8"))

    def line(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    text = '{\n"license": "Apache-2.0, see carriers.LICENSE",\n"sources": [\n'
    text += ",\n".join(line(source) for source in SOURCES.values())
    text += '\n],\n"carriers": {\n'
    text += ",\n".join(f"{line(plmn)}: {line(rows)}" for plmn, rows in carriers.items())
    (OUT / "carriers.json").write_text(text + "\n}\n}\n", encoding="utf-8")
    print(" ".join(f"{plmn}={len(rows)}" for plmn, rows in
                   sorted(carriers.items(), key=lambda item: -len(item[1])) if plmn[:3] in ("440", "441")))
    print(sum(map(len, carriers.values())), "connections of", len(carriers), "operators")


if __name__ == "__main__":
    main()
