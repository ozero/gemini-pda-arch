# SPDX-License-Identifier: MIT
"""A stand-in for the modem's AT port, and for the clock. Every SIM here is made up."""
import importlib.machinery
import importlib.util
import re
import sys
import threading
import types
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))


def load_modem():
    if "mt6797_modem" in sys.modules:
        return sys.modules["mt6797_modem"]
    loader = importlib.machinery.SourceFileLoader("mt6797_modem", str(BASE / "mt6797-modem.py"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("mt6797_modem", loader))
    sys.modules["mt6797_modem"] = module
    loader.exec_module(module)
    return module


def sim(imsi, iccid, spn="", gid1="", ad="00000002", spn_raw=None):
    if spn_raw is None:
        spn_raw = "01" + (spn.encode("ascii").hex().upper() if spn else "")
    return {"imsi": imsi, "iccid": iccid, "spn": spn_raw.ljust(34, "F"), "gid1": gid1, "ad": ad}


# The Rakuten SIM in the Gemini answers EF_AD with a row of FF, and has no GID1.
RAKUTEN = sim("440110000000001", "98180000000000000010", "Rakuten", ad="F" * 60)
IIJ_D = sim("440100000000002", "98180000000000000020", "IIJ")
IIJ_A = sim("440510000000003", "98180000000000000030", "IIJ")
POVO = sim("440510000000004", "98180000000000000040", gid1="26FF")
IPV4 = "100.64.0.10"
SECRETS = re.compile("|".join([r"\d{14,}", r"98180+[1-9]0", re.escape(IPV4), "secretpw", "secretuser"]))


class Clock(types.SimpleNamespace):
    """time, but sleeping only moves the clock. In a second thread it also waits a moment."""

    def __init__(self):
        import time
        super().__init__(now=1000.0, strftime=time.strftime, real=time)

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if threading.active_count() > 1:
            self.real.sleep(0.001)


class FakeAT:
    """SIMS are what each AT+CFUN=1 after a CFUN=0 finds in turn, the last one again and again:
    a sim(), None for an empty slot, "PIN" for a locked one."""

    def __init__(self, sims, registers=lambda apn, auth: True, radio=False):
        self.sims = list(sims)
        self.registers = registers
        self.radio = radio
        self.sim = self.sims[0] if radio else None
        self.started = radio
        self.attach = 4 if radio else 0
        self.apn, self.auth, self.erat = "", 0, ""
        self.rsrp = 64
        self.log = []
        self.closed = 0

    def close(self):
        self.closed += 1

    def index(self, prefix):
        return next(i for i, cmd in enumerate(self.log) if cmd.startswith(prefix))

    def sent(self, prefix):
        return [cmd for cmd in self.log if cmd.startswith(prefix)]

    def require(self, cmd, timeout=5.0):
        ok, text = self.command(cmd, timeout)
        if not ok:
            raise sys.modules["mt6797_modem"].ATError(cmd.split("=")[0] + ": rejected")
        return text

    def command(self, cmd, timeout=5.0):
        self.log.append(cmd)
        ok, text = self.answer(cmd)
        return ok, f"{cmd}\r\r\n{text}\r\n" + ("\r\nOK\r\n" if ok else "")

    def online(self):
        return (self.radio and isinstance(self.sim, dict) and self.attach == 4
                and self.registers(self.apn, self.auth))

    def answer(self, cmd):
        no_sim = (False, "+CME ERROR: SIM not inserted")
        if cmd == "AT+CFUN=0":
            self.radio = False
            return True, ""
        if cmd == "AT+CFUN=1":
            if not self.radio:
                if self.started and len(self.sims) > 1:
                    self.sims.pop(0)
                self.started = self.radio = True
                self.sim = self.sims[0]
            return True, ""
        if cmd == "AT+CFUN?":
            return True, f"+CFUN: {int(self.radio)}"
        if cmd == "AT+CPIN?":
            if not self.radio:
                return True, "+CPIN: READY"  # what the Gemini's modem says with the radio off
            return no_sim if self.sim is None else (True, "+CPIN: SIM PIN" if self.sim == "PIN" else "+CPIN: READY")
        if cmd.startswith("AT+EGTYPE="):
            self.attach = int(cmd[-1])
        if m := re.fullmatch(r'AT\+CGDCONT=0,"IPV4V6","([^"]*)",.*', cmd):
            self.apn = m[1]
        if m := re.fullmatch(r'AT\+CGAUTH=0,(\d),"([^"]*)","([^"]*)"', cmd):
            self.auth = int(m[1])
        if cmd == "AT+CIMI" or cmd.startswith("AT+CRSM="):
            if not self.radio or not isinstance(self.sim, dict):
                return no_sim
            if cmd == "AT+CIMI":
                return True, self.sim["imsi"]
            field = {12258: "iccid", 28486: "spn", 28478: "gid1", 28589: "ad"}[int(cmd.split(",")[1])]
            value = self.sim[field]
            return True, f'+CRSM: 144, 0, "{value}"' if value else "+CRSM: 148, 4"
        if cmd == "AT+CEREG?":
            return True, f"+CEREG: 3,{1 if self.online() else 2}"
        if cmd == "AT+CGATT?":
            return True, f"+CGATT: {int(self.online())}"
        if cmd == "AT+CGACT?":
            return True, f"+CGACT: 0,{int(self.online())}"
        if cmd == "AT+COPS?":
            return True, '+COPS: 0,0,"Test",7'
        if cmd == "AT+CSQ":
            return True, "+CSQ: 16, 99"
        if cmd == "AT+CESQ":
            return True, f"+CESQ: 99,99,255,255,25,{self.rsrp}"
        if cmd == "AT+CGPADDR=0":
            return True, f'+CGPADDR: 0,"{IPV4}"'
        if cmd == "AT+CGCONTRDP=0":
            return True, f'+CGCONTRDP: 0,5,"{self.apn}","{IPV4}","","192.0.2.53","192.0.2.54"'
        return True, ""
