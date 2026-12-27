#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Connect the MT6797 MD1 modem from a saved profile.

This is the PDALinux connection helper behind `gemini modem connect`,
`disconnect` and `status`. It implements the sequence verified on the Gemini
4G (X25) with Rakuten Mobile and IIJmio KDDI SIMs, including MediaTek's
AT+EGTYPE=4 attach, APN/authentication setup, CCMNI binding and wwan0 address,
default route and DNS configuration. The modem must already have been started
by the unit's own calibration registration (gemini-modem-calibration.service).

The profile lives in /etc/gemini/modem.json with mode 0600 and is never
printed with its password. Only one process opens the AT port at a time.
"""

from __future__ import annotations

import argparse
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
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from modem_carriers import Carriers

AT_PORT = "/dev/wwan0at0"
IFNAME = "wwan0"
# After Wi-Fi (networkd gives it 1024), so 4G carries the traffic only without Wi-Fi.
ROUTE_METRIC = "2048"
PROFILE = Path("/etc/gemini/modem.json")
LOCK = Path("/run/gemini-modem.lock")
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
    if any(ch in value for ch in ('"', "\r", "\n", "\0")):
        raise ModemError(f"{name}: quote/control characters are not allowed")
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


def configure_interface(ipv4: str, dns: list[str]) -> None:
    subprocess.run(["ip", "link", "set", "dev", IFNAME, "up"], check=True)
    for old in iface_ipv4():
        if old != ipv4:
            subprocess.run(["ip", "addr", "del", f"{old}/32", "dev", IFNAME],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["ip", "addr", "replace", f"{ipv4}/32", "dev", IFNAME], check=True)
    subprocess.run(["ip", "route", "replace", "default", "dev", IFNAME,
                    "metric", ROUTE_METRIC], check=True)
    if not dns:
        return
    if resolved_active():
        subprocess.run(["resolvectl", "dns", IFNAME, *dns], check=True)
        # Not the domain "~.": it would send every query over 4G even with Wi-Fi up.
        subprocess.run(["resolvectl", "default-route", IFNAME, "yes"], check=True)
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
    if not re.fullmatch(r"\d+(,\d+)*", erat):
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


def connect_modem(profile: dict, timeout: float, erat: str,
                  progress=print, stop_check=None) -> dict:
    at = WwanAT(AT_PORT)
    try:
        start_sim(at, stop_check)
        return attach(at, profile, erat, timeout, progress, stop_check)
    finally:
        at.close()


def disconnect_modem(progress=print) -> None:
    at = at_open()
    if at is not None:
        try:
            ok, _text = at.command("AT+CGACT=0,0", 10)
            if not ok:
                progress("warning: AT+CGACT=0,0 was rejected; interface teardown continues")
        except (OSError, ATError) as error:
            progress(f"warning: AT deactivation failed: {error}")
        finally:
            at.close()
    teardown_interface()


def load_profile(path: Path | None = None) -> dict | None:
    path = PROFILE if path is None else path
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ModemError(f"cannot read profile {path}: {error}") from error
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ModemError(f"profile {path} is not valid JSON") from error
    if not isinstance(data, dict) or not isinstance(data.get("apn"), str):
        raise ModemError(f"profile {path} is malformed")
    data.setdefault("auth", 0)
    data.setdefault("user", "")
    data.setdefault("password", "")
    data.setdefault("erat", "3,4")
    data.setdefault("auto", True)
    return data


def save_profile(profile: dict, path: Path | None = None) -> None:
    path = PROFILE if path is None else path
    path.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".modem.", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(profile, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class Lock:
    def __init__(self, blocking: bool = True):
        self.blocking = blocking
        self.fd = -1

    def __enter__(self) -> "Lock":
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        flags = fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(self.fd, flags)
        except OSError:
            os.close(self.fd)
            self.fd = -1
            raise
        return self

    def __exit__(self, *_exc) -> None:
        if self.fd >= 0:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = -1


def require_root() -> None:
    if os.geteuid() != 0:
        raise ModemError("this operation needs root; run it with sudo")


def cmd_connect(args: argparse.Namespace) -> int:
    require_root()
    if args.apn is not None:
        password = args.password
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        profile = {
            "apn": check_at_string("apn", args.apn),
            "auth": args.auth,
            "user": args.user,
            "password": check_at_string("password", password),
            "erat": args.erat,
            "auto": True,
        }
        if not profile["apn"]:
            raise ModemError("--apn must not be empty")
        save_profile(profile)
        force = True
    else:
        profile = load_profile()
        if profile is None:
            raise ModemError("no saved profile; pass --apn APN (and authentication if needed)")
        profile["auto"] = True
        save_profile(profile)
        force = False

    if not profile.get("auto", True):
        profile["auto"] = True
        save_profile(profile)

    with Lock(blocking=True):
        if not force and is_connected():
            print("already connected; use --apn to change the profile")
            return 0
        if not os.path.exists(AT_PORT):
            raise ModemError(f"{AT_PORT} is missing; the modem has not cold-started")
        result = connect_modem(profile, args.timeout, profile.get("erat", "3,4"))
    print(f"connected: apn={profile['apn']} ipv4={result['ipv4']} "
          f"dns={','.join(result['dns']) if result['dns'] else '-'}")
    if result["cops"]:
        print(result["cops"])
    enable_daemon()
    return 0


def enable_daemon() -> None:
    if not shutil.which("systemctl"):
        return
    subprocess.run(["systemctl", "start", "--no-block", "gemini-modem.service"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def cmd_disconnect(args: argparse.Namespace) -> int:
    require_root()
    profile = load_profile()
    if profile is not None:
        profile["auto"] = False
        save_profile(profile)
    with Lock(blocking=True):
        disconnect_modem()
    print("disconnected; automatic reconnection is off until the next connect")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    profile = load_profile()
    if profile is None:
        print("profile: none")
    else:
        password = "<set>" if profile.get("password") else "<empty>"
        print(f"profile: apn={profile['apn']} auth={profile.get('auth', 0)} "
              f"user={profile.get('user', '')} password={password} "
              f"auto={'yes' if profile.get('auto', True) else 'no'}")
    print(f"port: {AT_PORT} present={'yes' if os.path.exists(AT_PORT) else 'no'}")
    if os.geteuid() != 0:
        if os.path.exists(AT_PORT):
            print("at: permission denied (run with sudo for registration status)")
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


def daemon(_args: argparse.Namespace) -> int:
    require_root()
    stop = False

    def handle(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    log("started")
    waiting_port = False
    backoff_until = 0.0
    def should_stop() -> bool:
        return stop

    def pause(seconds: float) -> None:
        try:
            sleep_check(seconds, should_stop)
        except InterruptedError_:
            pass

    while not stop:
        try:
            profile = load_profile()
        except ModemError as error:
            log(str(error))
            profile = None
        if profile is None or not profile.get("auto", True):
            waiting_port = False
            pause(10)
            continue
        if not os.path.exists(AT_PORT):
            if not waiting_port:
                log(f"waiting for {AT_PORT}")
                waiting_port = True
            pause(5)
            continue
        waiting_port = False
        if is_connected():
            pause(10)
            continue
        if time.monotonic() < backoff_until:
            pause(5)
            continue
        try:
            with Lock(blocking=False):
                if is_connected():
                    continue
                log("connecting saved profile")
                result = connect_modem(profile, 90.0, profile.get("erat", "3,4"),
                                       progress=lambda line: log(line),
                                       stop_check=should_stop)
                log(f"connected ipv4={result['ipv4']}")
        except BlockingIOError:
            pause(5)
            continue
        except InterruptedError_:
            break
        except (OSError, ModemError, subprocess.CalledProcessError) as error:
            log(f"connect failed: {error}")
            backoff_until = time.monotonic() + 60
        pause(10)
    log("stopped")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_connect = sub.add_parser("connect", help="save the profile and connect")
    p_connect.add_argument("--apn", help="APN; omit to use the saved profile")
    p_connect.add_argument("--auth", type=int, choices=(0, 1, 2), default=0,
                           help="AT+CGAUTH authentication (0 none, 1 PAP, 2 CHAP)")
    p_connect.add_argument("--user", default="")
    p_connect.add_argument("--password", default="")
    p_connect.add_argument("--password-stdin", action="store_true",
                           help="read the password from the first line of standard input")
    p_connect.add_argument("--erat", default="3,4",
                           help="AT+ERAT value (default 3,4: LTE only/prefer)")
    p_connect.add_argument("--timeout", type=float, default=90.0,
                           help="seconds to wait for CEREG/CGATT attachment")

    sub.add_parser("disconnect", help="disconnect and turn automatic reconnection off")
    sub.add_parser("status", help="show profile, modem and interface status")
    sub.add_parser("daemon", help="connect a saved profile at boot and reconnect")

    args = parser.parse_args()
    handlers = {
        "connect": cmd_connect,
        "disconnect": cmd_disconnect,
        "status": cmd_status,
        "daemon": daemon,
    }
    try:
        return handlers[args.command](args)
    except (OSError, ModemError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
