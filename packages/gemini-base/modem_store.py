# SPDX-License-Identifier: MIT
"""The saved 4G settings, one set for each SIM: /etc/gemini/modem.json.

A SIM is known by a salted hash of its number (ICCID), never by the number. Settings from before
SIMs were told apart are kept as "legacy" until a SIM they fit is used.
"""
import hashlib
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

FIELDS = ("label", "apn", "auth", "user", "password")


class StoreError(RuntimeError):
    pass


def _is_complete(value) -> bool:
    return (isinstance(value, dict) and type(value.get("auth")) is int and value["auth"] in (0, 1, 2, 3)
            and all(isinstance(value.get(key), str) for key in ("label", "apn", "user", "password")))


def _is_profile(value) -> bool:
    """The one profile from before, where only the APN had to be there."""
    return (isinstance(value, dict) and isinstance(value.get("apn"), str)
            and value.get("auth", 0) in (0, 1, 2, 3)
            and all(isinstance(value.get(key, ""), str) for key in ("label", "user", "password", "erat")))


def load(path: Path) -> dict:
    """The settings. "new" in them means that the file has to be written before a sim_key() is
    given out: the salt was made just now."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return {"version": 2, "auto": False, "salt": secrets.token_hex(16), "last": "", "sims": {}, "new": True}
    except OSError as error:
        raise StoreError(f"cannot read {path}: {error.strerror}") from None
    try:
        data = json.loads(raw)
    except ValueError:  # the text is left out: it can hold a password
        raise StoreError(f"{path} is not valid") from None
    if _is_profile(data) and "version" not in data:
        return {"version": 2, "auto": data.get("auto", True) is True, "salt": secrets.token_hex(16),
                "last": "", "sims": {}, "legacy": data, "new": True}
    try:
        valid = (data["version"] == 2 and isinstance(data["auto"], bool) and isinstance(data["last"], str)
                 and len(bytes.fromhex(data["salt"])) > 0 and all(map(_is_complete, data["sims"].values()))
                 and ("legacy" not in data or _is_profile(data["legacy"])))
    except (KeyError, TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise StoreError(f"{path} is not valid")
    return data


def save(path: Path, data: dict) -> None:
    data.pop("new", None)
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".modem.", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2, sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def sim_key(data: dict, iccid_hex: str) -> str:
    return hashlib.scrypt(iccid_hex.upper().encode("ascii"), salt=bytes.fromhex(data["salt"]),
                          n=2**14, r=8, p=1, dklen=16).hex()


def recall(data: dict, key: str) -> dict | None:
    return data["sims"].get(key)


def remember(data: dict, key: str, profile: dict, erat: str) -> None:
    data["sims"][key] = {field: profile[field] for field in FIELDS} | {
        "erat": erat, "last_used": time.strftime("%Y-%m-%d")}
    data["last"] = key
    if data.get("legacy", {}).get("apn") == profile["apn"]:
        del data["legacy"]


def forget(data: dict, key: str) -> bool:
    return data["sims"].pop(key, None) is not None


def take_legacy(data: dict, candidates: list) -> dict | None:
    """The settings from before, when this SIM's operator has a connection with that APN."""
    legacy = data.get("legacy")
    for candidate in candidates:
        if legacy and candidate["apn"].lower() == legacy["apn"].lower():
            return {"label": candidate["label"], "apn": legacy["apn"], "auth": legacy.get("auth", 0),
                    "user": legacy.get("user", ""), "password": legacy.get("password", "")}
    return None


def last_label(data: dict) -> str:
    return data["sims"].get(data["last"], {}).get("label", "")
