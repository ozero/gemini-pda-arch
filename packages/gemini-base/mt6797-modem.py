#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Mobile data on the MT6797 MD1 modem: on, off, and the settings of each SIM.

This is behind `gemini modem connect`, `disconnect`, `status` and `setup`, and the
gemini-modem service. It implements the sequence verified on the Gemini 4G (X25) with
Rakuten Mobile and IIJmio KDDI SIMs, including MediaTek's AT+EGTYPE=4 attach, APN and
authentication setup, CCMNI binding and wwan0 address, default route and DNS configuration.
The modem must already have been started by the unit's own calibration registration
(gemini-modem-calibration.service).

Each time mobile data goes on, the SIM is read again and its own settings are used: those it
connected with before, or the only ones that fit it in the bundled list. Otherwise the user
chooses; settings of another SIM are never tried. They are in /etc/gemini/modem.json (0600).
/run/gemini/mobile-data.json tells the bar and the setup page how it goes. The SIM's numbers
and the login are never printed. Only one process opens the AT port at a time.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import ipaddress
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import modem_store
from modem_carriers import Carriers

AT_PORT = "/dev/wwan0at0"
IFNAME = "wwan0"
# After Wi-Fi (networkd gives it 1024), so 4G carries the traffic only without Wi-Fi.
ROUTE_METRIC = "2048"
PROFILE = Path("/etc/gemini/modem.json")
# Set by hand, for every SIM; the file is there only when something was set.
OPTIONS = Path("/etc/gemini/modem-options.json")
DEFAULT_ERAT = "3,4"
LOCK = Path("/run/gemini-modem.lock")
WANT = Path("/run/gemini-modem.want")
STATE = Path("/run/gemini/mobile-data.json")
CARRIERS = Path(__file__).resolve().parent
# The Gemini has no font for Japanese and Chinese.
NO_FONT = re.compile("[\u3000-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]")
RESOLV_CONF = Path("/etc/resolv.conf")


class ModemError(RuntimeError):
    pass


class ATError(ModemError):
    pass


class NoSim(ModemError):
    pass


class SimLocked(ModemError):
    pass


class NoRegistration(ModemError):
    pass


class InterruptedError_(ModemError):
    pass


class SimChanged(ModemError):
    pass


def sleep_check(seconds: float, stop_check=None) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stop_check is not None and stop_check():
            raise InterruptedError_("interrupted")
        time.sleep(min(0.5, max(0.0, end - time.monotonic())))


def wait_sim_ready(at: WwanAT, timeout: float = 15.0, stop_check=None) -> None:
    deadline = time.monotonic() + timeout
    absent_since = None
    while time.monotonic() < deadline:
        if stop_check is not None and stop_check():
            raise InterruptedError_("interrupted")
        ok, text = at.command("AT+CPIN?", 5)
        if ok and "+CPIN: READY" in text:
            # Give MD1 a brief settle window for +EIND: 1 (SIM EF init) before
            # triggering PS attach with AT+EGTYPE=4.
            sleep_check(2.0, stop_check)
            return
        if m := re.search(r"\+CPIN:\s*([A-Z0-9 -]+)", text):
            raise SimLocked(f"SIM is not ready ({m.group(1).strip()}); PIN/PUK unlock is not supported")
        if "SIM not inserted" in text:
            # A SIM that is only starting can say this at first.
            if absent_since is None:
                absent_since = time.monotonic()
            elif time.monotonic() - absent_since >= 5.0:
                raise NoSim("no SIM card detected")
        else:
            absent_since = None
        sleep_check(1.0, stop_check)
    raise ATError(f"SIM did not become READY within {timeout:.0f}s")


class WwanAT:
    def __init__(self, path: str):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC)

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def drain(self, timeout: float = 0.1) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            readable, _, _ = select.select([self.fd], [], [], 0.02)
            if not readable:
                continue
            try:
                if not os.read(self.fd, 4096):
                    break
            except OSError:
                break

    # Errors name the command only, never its arguments or the whole answer: those hold the
    # login and the SIM's numbers, and errors go to the journal.
    def command(self, cmd: str, timeout: float = 5.0) -> tuple[bool, str]:
        name = cmd.split("=")[0]
        self.drain()
        os.write(self.fd, (cmd + "\r").encode("ascii"))
        buf = b""
        text = ""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            readable, _, _ = select.select([self.fd], [], [], 0.1)
            if readable:
                chunk = os.read(self.fd, 4096)
                if not chunk:
                    raise ATError(f"{name}: AT port closed")
                buf += chunk
            text = buf.decode("utf-8", "replace")
            lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
            for line in lines:
                if line == "OK":
                    return True, text
                if line == "ERROR" or line.startswith(("+CME ERROR:", "+CMS ERROR:")):
                    return False, text
        raise ATError(f"{name}: timeout after {timeout:.0f}s")

    def require(self, cmd: str, timeout: float = 5.0) -> str:
        ok, text = self.command(cmd, timeout)
        if not ok:
            m = re.search(r"\+CM[ES] ERROR:[^\r\n]*", text)
            reason = re.sub(r"\d{6,}", "#", m.group(0)) if m else "ERROR"
            raise ATError(f"{cmd.split('=')[0]}: rejected ({reason})")
        return text


def check_at_string(name: str, value: str) -> str:
    if not value.isascii() or not value.isprintable() or '"' in value:
        raise ModemError(f"{name}: only printable ASCII without quotes is allowed")
    return value


def parse_cereg(text: str) -> int | None:
    for line in text.splitlines():
        if line.startswith("+CEREG:"):
            fields = [f.strip() for f in line.split(":", 1)[1].split(",")]
            if len(fields) >= 2 and fields[1].isdigit():
                return int(fields[1])
    return None


def parse_cgatt(text: str) -> int | None:
    m = re.search(r"\+CGATT:\s*(\d+)", text)
    return int(m.group(1)) if m else None


def parse_cgact0(text: str) -> bool | None:
    for line in text.splitlines():
        m = re.match(r"\+CGACT:\s*0\s*,\s*(\d+)", line.strip())
        if m:
            return m.group(1) == "1"
    return None


def parse_ipv4_from_cgpaddr(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith("+CGPADDR:"):
            for value in re.findall(r'"([^"]*)"', line):
                try:
                    return str(ipaddress.IPv4Address(value))
                except ValueError:
                    continue
    return None


def parse_dns_from_cgcontrdp(text: str) -> list[str]:
    dns: list[str] = []
    for line in text.splitlines():
        if not line.startswith("+CGCONTRDP:"):
            continue
        try:
            fields = next(csv.reader([line.split(":", 1)[1].strip()]))
        except (StopIteration, csv.Error):
            continue
        for value in fields[5:7]:
            try:
                addr = str(ipaddress.IPv4Address(value))
            except ValueError:
                continue
            if addr not in dns:
                dns.append(addr)
    return dns


def parse_csq(text: str) -> str | None:
    m = re.search(r"\+CSQ:\s*(\d+)\s*,\s*(\d+)", text)
    return f"{m.group(1)},{m.group(2)}" if m else None


def parse_cops(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith("+COPS:"):
            return line.strip()
    return None


def run_ip(args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["ip", *args], text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=check)


def iface_ipv4(ifname: str = IFNAME) -> list[str]:
    result = run_ip(["-4", "-o", "addr", "show", "dev", ifname])
    if result.returncode != 0:
        return []
    found = []
    for line in result.stdout.splitlines():
        m = re.search(r"\binet\s+(\S+)/(\d+)", line)
        if m:
            found.append(m.group(1))
    return found


def default_routes() -> list[tuple[str, str]]:
    result = run_ip(["route", "show", "default"])
    if result.returncode != 0:
        return []
    routes = []
    for line in result.stdout.splitlines():
        m = re.search(r"^default\s+(?:via\s+(\S+)\s+)?dev\s+(\S+)", line)
        if m:
            routes.append((m.group(1) or "", m.group(2)))
    return routes


def is_connected() -> bool:
    return bool(iface_ipv4()) and any(dev == IFNAME for _via, dev in default_routes())


def resolved_active() -> bool:
    if not shutil.which("resolvectl") or not shutil.which("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", "systemd-resolved"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


def run_checked(*command: str) -> None:
    """Run COMMAND. Its error has no arguments: they hold the address, and errors are logged."""
    if subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        raise ModemError(f"{command[0]} {command[1]}: failed")


def configure_interface(ipv4: str, dns: list[str]) -> None:
    run_checked("ip", "link", "set", "dev", IFNAME, "up")
    for old in iface_ipv4():
        if old != ipv4:
            subprocess.run(["ip", "addr", "del", f"{old}/32", "dev", IFNAME],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run_checked("ip", "addr", "replace", f"{ipv4}/32", "dev", IFNAME)
    run_checked("ip", "route", "replace", "default", "dev", IFNAME, "metric", ROUTE_METRIC)
    if not dns:
        return
    if resolved_active():
        run_checked("resolvectl", "dns", IFNAME, *dns)
        # Not the domain "~.": it would send every query over 4G even with Wi-Fi up.
        run_checked("resolvectl", "default-route", IFNAME, "yes")
    else:
        with RESOLV_CONF.open("w", encoding="ascii") as f:
            f.write(f"# Written by gemini modem ({IFNAME})\n")
            for server in dns:
                f.write(f"nameserver {server}\n")


def teardown_interface() -> None:
    run_ip(["route", "del", "default", "dev", IFNAME])
    run_ip(["addr", "flush", "dev", IFNAME])
    if resolved_active():
        subprocess.run(["resolvectl", "revert", IFNAME],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def at_open(path: str = AT_PORT) -> WwanAT | None:
    try:
        return WwanAT(path)
    except OSError:
        return None


# GSM 7-bit default alphabet (3GPP TS 23.038), one character for each code.
GSM7 = ("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
        "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
EF_ICCID, EF_SPN, EF_GID1, EF_AD = 12258, 28486, 28478, 28589


@dataclass(repr=False)
class Sim:
    """What a SIM says about itself. Only the operator code and the name may be shown."""
    iccid: str  # the card's number, as the hexadecimal digits of its file
    plmn: str
    spn: str
    gid1: str


def read_ef(at: WwanAT, file: int, length: int) -> str:
    ok, text = at.command(f"AT+CRSM=176,{file},0,0,{length}", 5)
    m = re.search(r'\+CRSM:\s*144\s*,\s*\d+\s*,\s*"?([0-9A-Fa-f]*)"?', text) if ok else None
    return m.group(1).upper() if m else ""


def decode_spn(value: str) -> str:
    """The operator name on the SIM, or nothing when it is in a rare or broken coding."""
    try:
        data = bytes.fromhex(value)[1:]
        if data[:1] == b"\x80":
            text = data[1:]
            while text[-2:] == b"\xff\xff" or len(text) % 2:
                text = text[:-2] if len(text) % 2 == 0 else text[:-1]
            name = text.decode("utf-16-be")
        elif data[:1] in (b"\x81", b"\x82"):
            return ""
        else:
            name = "".join(GSM7[code] for code in data.split(b"\xff")[0] if code < 128)
    except (ValueError, IndexError):
        return ""
    return "".join(ch for ch in name if ch.isprintable()).strip()


def radio_off(at: WwanAT) -> None:
    at.require("AT+CFUN=0", 10)


def start_sim(at: WwanAT, stop_check=None) -> None:
    """Start the radio without connecting. The radio off and on again makes the modem read
    the SIM anew; with it off, no SIM can be read."""
    radio_off(at)
    at.require("AT+CMEE=2")
    at.require("AT+EGTYPE=0")
    at.require("AT+CFUN=1", 20)
    wait_sim_ready(at, stop_check=stop_check)


def read_sim(at: WwanAT, carriers: Carriers) -> Sim:
    iccid = read_ef(at, EF_ICCID, 10)
    ok, text = at.command("AT+CIMI", 5)
    m = re.search(r"^\s*(\d{6})\d{4,9}\s*$", text, re.M) if ok else None
    if not iccid.strip("F") or not m:
        raise NoSim("the SIM card cannot be read")
    ad = read_ef(at, EF_AD, 0)
    digits = int(ad[7], 16) if len(ad) >= 8 else None
    return Sim(iccid, carriers.plmn(m.group(1), digits if digits in (2, 3) else None),
               decode_spn(read_ef(at, EF_SPN, 17)), read_ef(at, EF_GID1, 0))


def signal_bars(at: WwanAT) -> int | None:
    ok, text = at.command("AT+CESQ", 5)
    m = re.search(r"\+CESQ:(?:\s*\d+\s*,){5}\s*(\d+)", text) if ok else None
    if not m or int(m.group(1)) > 97:
        return None
    rsrp = int(m.group(1)) - 141  # dBm
    return next((bars for bars, least in ((5, -98), (4, -108), (3, -118), (2, -128)) if rsrp >= least), 1)


def is_erat(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9]+(,[0-9]+)*", value) is not None


def load_options() -> dict:
    """What OPTIONS says. A mistake in it is told, but does not stop mobile data."""
    try:
        options = json.loads(OPTIONS.read_bytes())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        options = None
    if isinstance(options, dict) and is_erat(options.get("erat", DEFAULT_ERAT)):
        return options
    complain(f"{OPTIONS} is not valid; using the network mode {DEFAULT_ERAT}")
    return {}


def erat_from_before(data: dict, key: str, apn: str) -> str | None:
    """A network mode saved with the SIM's settings, where it was kept before OPTIONS."""
    legacy = data.get("legacy", {})
    saved = modem_store.recall(data, key) or (legacy if legacy.get("apn") == apn else {})
    erat = saved.get("erat")
    return erat if is_erat(erat) and erat != DEFAULT_ERAT and not OPTIONS.exists() else None


def attach(at: WwanAT, profile: dict, erat: str, timeout: float,
           progress=print, stop_check=None) -> dict:
    """Connect with PROFILE, after start_sim()."""
    for label in ("apn", "user", "password"):
        check_at_string(label, profile[label])
    auth = profile["auth"]
    if auth not in (0, 1, 2):
        raise ModemError("auth must be 0 (none), 1 (PAP) or 2 (CHAP)")
    if not profile["apn"]:
        raise ModemError("apn must not be empty")
    if not is_erat(erat):
        raise ModemError("erat must be numbers with commas")

    at.require("AT+CEREG=3")
    for cid in (0, 1):
        at.require(f'AT+CGDCONT={cid},"IPV4V6","{profile["apn"]}",,0,0,0,0,0,0')
    at.require('AT+EGDCONT=0,"IPV4V6"')
    for cid in (0, 1):
        at.require(f'AT+CGAUTH={cid},{auth},"{profile["user"]}","{profile["password"]}"')
    at.require("AT+EAPNSYNC")
    at.require(f"AT+ERAT={erat}")
    at.require("AT+EGTYPE=4")

    deadline = time.monotonic() + timeout
    last = None
    while True:
        if stop_check is not None and stop_check():
            raise InterruptedError_("interrupted")
        stat = parse_cereg(at.command("AT+CEREG?", 5)[1])
        attached = parse_cgatt(at.command("AT+CGATT?", 5)[1])
        if (stat, attached) != last:
            progress(f"CEREG stat={stat} CGATT={attached}")
            last = (stat, attached)
        if stat in (1, 5) and attached == 1:
            break
        if time.monotonic() >= deadline:
            csq = parse_csq(at.command("AT+CSQ", 5)[1]) or "?"
            raise NoRegistration(f"LTE did not register/attach within {timeout:.0f}s (CSQ={csq})")
        sleep_check(3.0, stop_check)

    cops = parse_cops(at.command("AT+COPS?", 5)[1])
    ipv4 = parse_ipv4_from_cgpaddr(at.command("AT+CGPADDR=0", 5)[1])
    if not ipv4:
        raise ATError("no IPv4 address from AT+CGPADDR=0")
    dns = parse_dns_from_cgcontrdp(at.command("AT+CGCONTRDP=0", 5)[1])
    at.require('AT+CGDATA="M-CCMNI",0,1', 10)
    sleep_check(1.0, stop_check)
    configure_interface(ipv4, dns)
    return {"ipv4": ipv4, "dns": dns, "cops": cops}


def open_port() -> WwanAT:
    if not os.path.exists(AT_PORT):
        raise ModemError(f"{AT_PORT} is missing; the modem has not cold-started")
    return WwanAT(AT_PORT)


def write_state(state: str, operator: str = "", bars: int | None = None, reason: str = "") -> None:
    """Tell the bar and the setup page. Everyone can read it: nothing private goes in."""
    text = json.dumps({"state": state, "bars": bars, "operator": operator, "reason": reason}) + "\n"
    STATE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE.with_name(f".{STATE.name}.{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    temporary.chmod(0o644)
    os.replace(temporary, STATE)


def read_state() -> dict:
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data: dict, path: Path | None = None, mode: int = 0o600) -> None:
    path = path or PROFILE
    try:
        modem_store.save(path, data, mode)
    except OSError as error:
        raise modem_store.StoreError(f"cannot write {path}: {error.strerror}") from None


class Lock:
    def __init__(self, blocking: bool = True):
        self.blocking = blocking
        self.fd = -1

    def __enter__(self) -> "Lock":
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if not self.blocking:
                self.close()
                raise
            # Holding WANT asks whoever has the port to give up what they try; see wanted().
            want = os.open(WANT, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(want, fcntl.LOCK_EX)
                fcntl.flock(self.fd, fcntl.LOCK_EX)
            except BaseException:
                self.close()
                raise
            finally:
                os.close(want)
        return self

    def close(self) -> None:
        os.close(self.fd)
        self.fd = -1

    def __exit__(self, *_exc) -> None:
        if self.fd >= 0:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = -1


def wanted() -> bool:
    """Whether someone waits for the port. Only for the holder of the lock."""
    try:
        fd = os.open(WANT, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def require_root() -> None:
    if os.geteuid() != 0:
        raise ModemError("this operation needs root; run it with sudo")


def name_of(sim: Sim) -> str:
    return sim.spn if sim.spn and not NO_FONT.search(sim.spn) else sim.plmn


def find_settings(data: dict, sim: Sim, carriers: Carriers) -> tuple[dict | None, list]:
    """What to connect a SIM with that is not known yet, or None when the user has to choose;
    and the choices."""
    chosen, candidates = carriers.decide(sim.plmn, sim.gid1, sim.spn)
    fitting = [chosen] if chosen else candidates
    return modem_store.take_legacy(data, fitting) or chosen, candidates


def to_choose(key: str, sim: Sim, candidates: list) -> dict:
    return {"result": "choose", "sim": key, "operator": name_of(sim), "plmn": sim.plmn,
            "candidates": candidates}


def attach_either(at: WwanAT, sim: Sim, settings: dict, erat: str, timeout: float,
                  progress, stop_check) -> int:
    """Attach, and return the login type that worked: "PAP or CHAP" (3) has to be tried."""
    auth = settings["auth"]
    if auth != 3:
        attach(at, settings, erat, timeout, progress, stop_check)
        return auth
    try:
        attach(at, settings | {"auth": 2}, erat, timeout, progress, stop_check)
        return 2
    except NoRegistration:
        progress("no connection with CHAP; trying PAP")
        start_sim(at, stop_check)
        if read_ef(at, EF_ICCID, 10) != sim.iccid:
            raise SimChanged("the SIM was changed") from None
        attach(at, settings | {"auth": 1}, erat, timeout, progress, stop_check)
        return 1


def connect_sim(request: dict | None = None, timeout: float = 90.0, erat: str | None = None,
                progress=print, stop_check=None) -> dict:
    """Read the SIM and connect it, with REQUEST or with what is known. Under the lock.

    REQUEST has the settings, and in "sim" the SIM they were chosen for, or None for any.
    ERAT is kept in OPTIONS once it has worked."""
    data = modem_store.load(PROFILE)
    options = load_options()
    carriers = Carriers.load(CARRIERS)
    at = open_port()
    apn, bars = "", None
    try:
        if not data["auto"] or "new" in data:
            data["auto"] = True
            save_settings(data)
        write_state("connecting")
        # What an earlier connection left would look like this one.
        teardown_interface()
        start_sim(at, stop_check)
        sim = read_sim(at, carriers)
        key = modem_store.sim_key(data, sim.iccid)
        settings, candidates = modem_store.recall(data, key), []
        if request is not None or settings is None:
            settings, candidates = find_settings(data, sim, carriers)
        if request is not None:
            if request["sim"] not in (None, key):
                raise SimChanged("the SIM was changed")
            settings = {field: request[field] for field in modem_store.FIELDS}
            settings["label"] = settings["label"] or next(
                (c["label"] for c in candidates if c["apn"] == settings["apn"]), name_of(sim))
        if settings is None:
            radio_off(at)
            write_state("choose", name_of(sim))
            return to_choose(key, sim, candidates)
        apn = settings["apn"]
        erat = erat or erat_from_before(data, key, apn)
        mode = erat or options.get("erat", DEFAULT_ERAT)
        write_state("connecting", settings["label"])
        try:
            auth = attach_either(at, sim, settings, mode, timeout, progress, stop_check)
        except NoRegistration:
            bars = signal_bars(at)
            raise
        write_state("connected", settings["label"], signal_bars(at))
        modem_store.remember(data, key, settings | {"auth": auth})
        try:
            if erat:
                save_settings(options | {"erat": erat}, OPTIONS, 0o644)
            save_settings(data)
        except modem_store.StoreError as error:
            progress(f"connected, but the settings were not saved: {error}")
        return {"result": "connected", "operator": settings["label"], "apn": apn}
    except Exception as error:
        error.details = {"apn": apn, "bars": bars}
        with contextlib.suppress(OSError, ModemError):
            radio_off(at)
        raise
    finally:
        at.close()


REASONS = ((modem_store.StoreError, "config"), (NoSim, "no-sim"), (SimLocked, "pin"),
           (NoRegistration, "no-signal"), (SimChanged, "changed"), (InterruptedError_, "interrupted"))
FAILURES = (OSError, ModemError, modem_store.StoreError, subprocess.CalledProcessError)


def failed(error: Exception) -> dict:
    """The result for ERROR, also told to the bar, unless mobile data is as it was before."""
    reason = next((name for kind, name in REASONS if isinstance(error, kind)), "modem")
    if getattr(error, "unchanged", False):
        pass
    elif reason == "no-sim":
        write_state("no-sim")
    elif reason != "interrupted":  # whoever interrupted writes the state
        write_state("failed", reason=reason)
    return {"result": "failed", "reason": reason, "apn": "", "bars": None} | getattr(error, "details", {})


def quiet(_line: str) -> None:
    pass


def complain(error: Exception) -> None:
    print(f"gemini-modem: {error}", file=sys.stderr)


def switch(action) -> dict:
    """Run ACTION with the port to itself, and turn what goes wrong into a result."""
    try:
        with Lock():
            try:
                return action()
            except FAILURES as error:
                complain(error)
                return failed(error)
    except OSError as error:
        complain(error)
        return {"result": "failed", "reason": "modem", "apn": "", "bars": None}


def switch_on(progress=quiet, timeout: float = 90.0, erat: str | None = None) -> dict:
    def action():
        data = modem_store.load(PROFILE)
        last = modem_store.recall(data, data["last"])
        if not erat and data["auto"] and last and is_connected() and read_state().get("state") == "connected":
            return {"result": "connected", "operator": last["label"], "apn": last["apn"]}
        return connect_sim(None, timeout, erat, progress, wanted)
    return switch(action)


def switch_use(request: dict, progress=quiet, timeout: float = 90.0, erat: str | None = None) -> dict:
    return switch(lambda: connect_sim(request, timeout, erat, progress, wanted))


def switch_list() -> dict:
    """The connections there are for this SIM. A running connection stays up."""
    def action():
        data = modem_store.load(PROFILE)
        carriers = Carriers.load(CARRIERS)
        at = open_port()
        connected = is_connected()
        try:
            if not connected:
                start_sim(at, wanted)
            sim = read_sim(at, carriers)
            key = modem_store.sim_key(data, sim.iccid)
            settings, candidates = find_settings(data, sim, carriers)
            if "new" in data:
                save_settings(data)
            if not (connected or settings or modem_store.recall(data, key)) and data["auto"]:
                write_state("choose", name_of(sim))
            return to_choose(key, sim, candidates)
        except FAILURES as error:
            error.unchanged = connected or not data["auto"]
            raise
        finally:
            try:
                if not connected:
                    radio_off(at)
            finally:
                at.close()
    return switch(action)


def switch_off() -> dict:
    def action():
        problem = None
        label = ""
        try:
            data = modem_store.load(PROFILE)
            label = modem_store.last_label(data)
            if data["auto"]:
                data["auto"] = False
                save_settings(data)
        except modem_store.StoreError as error:
            problem = error  # the radio goes off all the same
        try:
            at = open_port()
        except (OSError, ModemError):
            teardown_interface()  # no modem, so nothing is on
        else:
            try:
                with contextlib.suppress(OSError, ATError):
                    at.command("AT+CGACT=0,0", 10)
                teardown_interface()
                radio_off(at)
            finally:
                at.close()
        if problem:
            raise problem
        write_state("off", label)
        return {"result": "off"}
    return switch(action)


def switch_forget() -> dict:
    """Forget the settings of the SIM used last."""
    def action():
        data = modem_store.load(PROFILE)
        if modem_store.forget(data, data["last"]):
            save_settings(data)
        return {"result": "forgotten"}
    return switch(action)


FAILURE_TEXT = {
    "no-sim": "no SIM found; put it in, then try again",
    "pin": "this SIM asks for a PIN, which is not supported",
    "no-signal": "no connection; out of reach, or the wrong APN",
    "modem": "the modem does not answer; restart the Gemini",
    "config": f"{PROFILE} cannot be read or written",
    "changed": "the SIM was changed; try again",
    "interrupted": "stopped by another switch",
}


def print_result(result: dict) -> int:
    if result["result"] == "connected":
        print(f"connected: {result['operator']}, apn={result['apn']}")
        return 0
    if result["result"] == "choose":
        print(f"more than one connection is possible for this SIM ({result['plmn']}); "
              "choose it in: gemini modem setup")
        return 1
    if result["result"] == "failed":
        print(f"error: {FAILURE_TEXT[result['reason']]}", file=sys.stderr)
        return 1
    print("mobile data is off")
    return 0


def cmd_connect(args: argparse.Namespace) -> int:
    require_root()
    if args.erat is not None and not is_erat(args.erat):
        raise ModemError("--erat must be numbers with commas")
    if args.apn is None:
        result = switch_on(print, args.timeout, args.erat)
    else:
        password = args.password
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        for name, value in (("apn", args.apn), ("user", args.user), ("password", password)):
            check_at_string(name, value)
        if not args.apn:
            raise ModemError("--apn must not be empty")
        result = switch_use({"sim": None, "label": "", "apn": args.apn, "auth": args.auth,
                             "user": args.user, "password": password}, print, args.timeout, args.erat)
    enable_daemon()
    return print_result(result)


def enable_daemon() -> None:
    if not shutil.which("systemctl"):
        return
    subprocess.run(["systemctl", "start", "--no-block", "gemini-modem.service"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def cmd_disconnect(args: argparse.Namespace) -> int:
    require_root()
    return print_result(switch_off())


def cmd_status(args: argparse.Namespace) -> int:
    state = read_state()
    words = [state.get("state", "unknown"), state.get("operator"), state.get("reason")]
    print("mobile data: " + ", ".join(word for word in words if word))
    try:
        data = modem_store.load(PROFILE)
        print(f"automatic connection: {'on' if data['auto'] else 'off'}")
        for key, saved in data["sims"].items():
            print(f"SIM settings: {saved['label']}, apn={saved['apn']}"
                  + (" (used last)" if key == data["last"] else ""))
        if "legacy" in data:
            print(f"settings from before, for no SIM yet: apn={data['legacy']['apn']}")
    except modem_store.StoreError as error:
        print(f"settings: {error}")
    print(f"network mode (ERAT): {load_options().get('erat', DEFAULT_ERAT)}")
    print(f"port: {AT_PORT} present={'yes' if os.path.exists(AT_PORT) else 'no'}")
    if os.geteuid() != 0:
        if os.path.exists(AT_PORT):
            print("at: run with sudo for registration status")
        else:
            print("at: unavailable (modem not started or latched)")
    else:
        try:
            with Lock(blocking=False):
                at = at_open()
                if at is None:
                    print("at: unavailable (modem not started or latched)")
                else:
                    try:
                        _, cpin = at.command("AT+CPIN?", 5)
                        _, cereg = at.command("AT+CEREG?", 5)
                        _, cgatt = at.command("AT+CGATT?", 5)
                        _, cgact = at.command("AT+CGACT?", 5)
                        _, cops = at.command("AT+COPS?", 5)
                        _, csq = at.command("AT+CSQ", 5)
                        m_cpin = re.search(r"\+CPIN:\s*([^\r\n]+)", cpin)
                        sim_state = m_cpin.group(1).strip() if m_cpin else (
                            "absent" if "SIM not inserted" in cpin else "busy/unknown")
                        print(f"sim: {sim_state} csq={parse_csq(csq) or '-'}")
                        print(f"registration: CEREG stat={parse_cereg(cereg)} "
                              f"CGATT={parse_cgatt(cgatt)} CID0_active={parse_cgact0(cgact)}")
                        if parse_cops(cops):
                            print(parse_cops(cops))
                    except (OSError, ATError) as error:
                        print(f"at: query failed: {error}")
                    finally:
                        at.close()
        except BlockingIOError:
            print("at: busy (connection operation in progress)")
    ips = iface_ipv4()
    print(f"{IFNAME}: ipv4={','.join(ips) if ips else '-'}")
    routes = default_routes()
    via = [dev for _gw, dev in routes]
    print(f"default_route: {','.join(via) if via else '-'}")
    if resolved_active():
        result = subprocess.run(["resolvectl", "dns", IFNAME], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        dns_line = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "-"
        print(f"dns: {dns_line}")
    else:
        try:
            servers = [line.split()[1] for line in RESOLV_CONF.read_text().splitlines()
                       if line.startswith("nameserver ") and len(line.split()) > 1]
            print(f"dns: {','.join(servers) if servers else '-'}")
        except OSError:
            print("dns: -")
    print(f"connected: {'yes' if is_connected() else 'no'}")
    return 0


def log(message: str) -> None:
    print(f"gemini-modem: {message}", flush=True)


@dataclass
class Memory:
    """What the service remembers between its steps."""
    started: float | None = None
    port_seen: bool = False
    radio_checked: bool = False
    off_failure_told: bool = False
    bars_at: float = 0.0
    misses: int = 0
    # The last failure: the times of the state file and the settings then, to see whether
    # either changed since (not which is newer: the clock can be wrong), and when to try again.
    failure: int = 0
    settings: int = 0
    retry_at: float = 0.0

    def failed(self) -> None:
        self.failure, self.settings = changed_at(STATE), changed_at(PROFILE)
        self.retry_at = time.monotonic() + 60


def changed_at(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def watch_connection(memory: Memory, label: str) -> None:
    """Every 30 s: the signal, and whether the network still knows us. Under the lock."""
    try:
        at = open_port()
        try:
            stat = parse_cereg(at.command("AT+CEREG?", 5)[1])
            attached = parse_cgatt(at.command("AT+CGATT?", 5)[1])
            bars = signal_bars(at)
        finally:
            at.close()
    except (OSError, ModemError) as error:
        memory.misses += 1
        log(str(error))
        if memory.misses >= 2:
            write_state("failed", label, reason="modem")
        return
    if stat in (1, 5) and attached == 1:
        memory.misses = 0
        write_state("connected", label, bars)
        return
    memory.misses += 1
    write_state("connecting", label)
    if memory.misses >= 2:
        log("the network is gone; connecting again")
        memory.misses = 0
        teardown_interface()


def daemon_step(memory: Memory, stop_check=lambda: False) -> float | None:
    """Do what is due, and return the seconds until the next step, or None to end."""
    now = time.monotonic()
    if memory.started is None:
        memory.started = now
    if not os.path.exists(AT_PORT):
        if memory.port_seen:
            write_state("failed", reason="modem")
            return 10
        if now - memory.started >= 180:
            log("no modem; nothing to do")
            STATE.unlink(missing_ok=True)
            return None
        return 5
    memory.port_seen = True
    try:
        with Lock(blocking=False):
            try:
                return with_modem(memory, now, stop_check)
            except FAILURES as error:
                if read_state().get("reason") != "config" and not getattr(error, "told", False):  # said once
                    log(f"failed: {error}")
                failed(error)
                memory.failed()
                return 10
    except BlockingIOError:
        return 5


def with_modem(memory: Memory, now: float, stop_check) -> float:
    """The part of daemon_step() under the lock."""
    data = modem_store.load(PROFILE)
    if not data["auto"]:
        if not memory.radio_checked:
            try:
                at = open_port()
                try:
                    if not re.search(r"\+CFUN:\s*0", at.require("AT+CFUN?")):
                        radio_off(at)
                finally:
                    at.close()
            except FAILURES as error:
                error.told, memory.off_failure_told = memory.off_failure_told, True
                raise
            write_state("off", modem_store.last_label(data))
            memory.radio_checked, memory.off_failure_told = True, False
        return 10
    memory.radio_checked = memory.off_failure_told = False
    if is_connected():
        if now >= memory.bars_at:
            memory.bars_at = now + 30
            watch_connection(memory, modem_store.last_label(data))
        return 10
    # The switch command writes the state file too, so its results count here.
    state = read_state()
    waiting = state.get("state") == "choose" or state.get("reason") == "pin"
    if waiting or state.get("state") in ("failed", "no-sim"):
        if changed_at(STATE) != memory.failure:
            memory.failed()
        if waiting and changed_at(PROFILE) == memory.settings:
            return 10
        if not waiting and now < memory.retry_at:
            return 5
    log("connecting")
    result = connect_sim(progress=log, stop_check=lambda: stop_check() or wanted())
    if result["result"] == "choose":
        memory.failed()
    memory.bars_at = time.monotonic() + 30
    log(f"{result['result']}: {result['operator']}")
    return 10


def daemon(_args: argparse.Namespace) -> int:
    require_root()
    stop = False

    def handle(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    log("started")
    memory = Memory()
    while not stop:
        pause = daemon_step(memory, lambda: stop)
        if pause is None:
            break
        with contextlib.suppress(InterruptedError_):
            sleep_check(pause, lambda: stop)
    log("stopped")
    return 0


class BadRequest(Exception):
    pass


def parse_request(raw: bytes) -> dict:
    """The settings from the setup page. They come from the user and go into AT commands."""
    try:
        data = json.loads(raw) if len(raw) <= 4096 else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise BadRequest("not a JSON object of up to 4096 bytes")
    for key in ("sim", "label", "apn", "user", "password"):
        value = data.get(key)
        if not isinstance(value, str) or len(value) > 100 or not value.isprintable():
            raise BadRequest(f"{key} must be up to 100 printable characters")
        if key != "label" and (not value.isascii() or '"' in value):
            raise BadRequest(f"{key} must be ASCII without quotes")
    if not re.fullmatch(r"[0-9a-f]{32}", data["sim"]):
        raise BadRequest("sim must come from an earlier answer")
    if not data["apn"].strip():
        raise BadRequest("apn must not be empty")
    if type(data.get("auth")) is not int or data["auth"] not in (0, 1, 2, 3):
        raise BadRequest("auth must be 0, 1, 2 or 3")
    return {key: data[key] for key in ("sim", *modem_store.FIELDS)}


def cmd_switch(args: argparse.Namespace) -> int:
    """What modem-switch runs: the answer is one line of JSON, also when it did not work."""
    require_root()
    if args.word == "use":
        try:
            request = parse_request(sys.stdin.buffer.read(4097))
        except BadRequest as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        result = switch_use(request)
    else:
        result = {"on": switch_on, "off": switch_off, "list": switch_list, "forget": switch_forget}[args.word]()
    if args.word in ("on", "use"):
        enable_daemon()
    try:
        print(json.dumps(result), flush=True)
    except BrokenPipeError:
        # The window was closed meanwhile. Python would complain about it again at the end.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_connect = sub.add_parser("connect", help="connect the SIM and remember its settings")
    p_connect.add_argument("--apn", help="APN; omit to use what is known about the SIM")
    p_connect.add_argument("--auth", type=int, choices=(0, 1, 2, 3), default=0,
                           help="login type (0 none, 1 PAP, 2 CHAP, 3 PAP or CHAP)")
    p_connect.add_argument("--user", default="")
    p_connect.add_argument("--password", default="")
    p_connect.add_argument("--password-stdin", action="store_true",
                           help="read the password from the first line of standard input")
    p_connect.add_argument("--erat",
                           help="network mode (AT+ERAT), kept for every SIM (3,4 if never set: LTE only/prefer)")
    p_connect.add_argument("--timeout", type=float, default=90.0,
                           help="seconds to wait for CEREG/CGATT attachment")

    sub.add_parser("disconnect", help="switch mobile data off, radio included")
    sub.add_parser("status", help="show settings, modem and interface status")
    sub.add_parser("daemon", help="connect at boot and reconnect")

    p_switch = sub.add_parser("switch", help="for modem-switch")
    p_switch.add_argument("word", choices=("on", "use", "off", "list", "forget"))

    args = parser.parse_args(argv)
    handlers = {
        "connect": cmd_connect,
        "disconnect": cmd_disconnect,
        "status": cmd_status,
        "daemon": daemon,
        "switch": cmd_switch,
    }
    try:
        return handlers[args.command](args)
    except FAILURES as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
