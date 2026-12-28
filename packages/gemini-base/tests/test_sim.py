# SPDX-License-Identifier: MIT
"""Reading the SIM, connecting with it, and errors that give nothing private away."""
import os
import pty
import threading
import tty
import unittest
from unittest import mock

import fake_at
from fake_at import BASE, RAKUTEN, SECRETS, Clock, FakeAT, sim

m = fake_at.load_modem()
C = m.Carriers.load(BASE)
PROFILE = {"label": "Test", "apn": "iijmio.jp", "auth": 2, "user": "secretuser", "password": "secretpw"}


class Case(unittest.TestCase):
    def setUp(self):
        for name, value in (("time", Clock()), ("configure_interface", mock.Mock())):
            patch = mock.patch.object(m, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def read(self, card):
        at = FakeAT([card])
        m.start_sim(at)
        return m.read_sim(at, C)


class ReadSim(Case):
    def test_rakuten(self):
        card = self.read(RAKUTEN)
        self.assertEqual((card.plmn, card.spn, card.gid1), ("44011", "Rakuten", ""))
        self.assertEqual(card.iccid, RAKUTEN["iccid"])

    def test_mnc_length_from_the_sim(self):
        self.assertEqual(self.read(sim("310260000000005", "98180000000000000050", ad="00000003")).plmn, "310260")
        self.assertEqual(self.read(sim("440101000000005", "98180000000000000050", ad="00000002")).plmn, "44010")

    def test_gid1_keeps_its_padding(self):
        self.assertEqual(self.read(fake_at.POVO).gid1, "26FF")

    def test_spn_control_characters(self):
        spn = self.read(sim("440110000000005", "98180000000000000050", spn_raw="011B5B324A41")).spn
        self.assertTrue(spn.isprintable())
        self.assertTrue(spn.endswith("A"))
        self.assertNotIn("\x1b", spn)

    def test_spn_ucs2(self):
        self.assertEqual(self.read(sim("440110000000005", "98180000000000000050", spn_raw="0180697D5929")).spn, "楽天")

    def test_spn_garbage_is_empty(self):
        for raw in ("0181FFFF", "018205", "01", "", "0", "ZZZZ", "0180D800"):
            card = sim("440110000000005", "98180000000000000050") | {"spn": raw}
            self.assertEqual(self.read(card).spn, "", raw)

    def test_no_sim(self):
        with self.assertRaises(m.NoSim):
            self.read(None)

    def test_a_sim_that_needs_a_moment(self):
        at = FakeAT([RAKUTEN])
        answers = iter([(False, "+CME ERROR: SIM not inserted")] * 2)
        real = at.answer
        at.answer = lambda cmd: next(answers, None) or real(cmd) if cmd == "AT+CPIN?" else real(cmd)
        m.start_sim(at)
        self.assertEqual(m.read_sim(at, C).plmn, "44011")

    def test_pin(self):
        at = FakeAT(["PIN"])
        with self.assertRaises(m.SimLocked):
            m.start_sim(at)
        self.assertEqual({cmd for cmd in at.log if "PIN" in cmd}, {"AT+CPIN?"})

    def test_repr_holds_no_secrets(self):
        self.assertNotRegex(repr(self.read(RAKUTEN)), SECRETS)


class Attach(Case):
    def test_order(self):
        at = FakeAT([RAKUTEN])
        m.start_sim(at)
        m.read_sim(at, C)
        m.attach(at, PROFILE, "3,4", 90, lambda line: None)
        order = [at.index(cmd) for cmd in ("AT+CFUN=0", "AT+EGTYPE=0", "AT+CFUN=1", "AT+CRSM=176,12258",
                                           "AT+CGDCONT=0", "AT+CGAUTH=0", "AT+EGTYPE=4", "AT+CGDATA")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("AT+CFUN=1,1", at.log)
        m.configure_interface.assert_called_once_with(fake_at.IPV4, ["192.0.2.53", "192.0.2.54"])

    def test_no_registration(self):
        at = FakeAT([RAKUTEN], registers=lambda apn, auth: False)
        m.start_sim(at)
        with self.assertRaises(m.NoRegistration):
            m.attach(at, PROFILE, "3,4", 90, lambda line: None)
        m.configure_interface.assert_not_called()

    def test_quotes_never_reach_the_modem(self):
        for key in ("apn", "user", "password"):
            for value in ('x"\r\nAT+CFUN=1,1', "x\x1b", "é"):
                at = FakeAT([RAKUTEN])
                with self.assertRaises(m.ModemError):
                    m.attach(at, PROFILE | {key: value}, "3,4", 90, lambda line: None)
                self.assertEqual(at.log, [])
        for erat in ("", "3,4\r\nAT+CFUN=1,1", "x"):
            at = FakeAT([RAKUTEN])
            with self.assertRaises(m.ModemError):
                m.attach(at, PROFILE, erat, 90, lambda line: None)
            self.assertEqual(at.log, [])

    def test_bars(self):
        at = FakeAT([RAKUTEN], radio=True)
        for value, bars in ((64, 5), (43, 5), (42, 4), (33, 4), (32, 3), (23, 3), (22, 2), (13, 2), (12, 1),
                            (0, 1), (255, None)):
            at.rsrp = value
            self.assertEqual(m.signal_bars(at), bars, value)


class InterfaceErrors(unittest.TestCase):
    def test_a_failing_command_does_not_show_the_address(self):
        real = m.subprocess.run
        with mock.patch.object(m, "iface_ipv4", return_value=[]), \
                mock.patch.object(m, "resolved_active", return_value=True):
            for bad in ("addr", "dns"):
                def run(command, **more):
                    return real(["false" if bad in command else "true"], **more)
                with mock.patch.object(m.subprocess, "run", run), self.assertRaises(m.ModemError) as caught:
                    m.configure_interface(fake_at.IPV4, ["192.0.2.53"])
                self.assertNotRegex(str(caught.exception), SECRETS)
                self.assertNotIn("192.0.2.53", str(caught.exception))


class PortErrors(unittest.TestCase):
    """The real port class, on a pseudo-terminal that rejects everything or stays silent."""

    def errors(self, reply):
        master, slave = pty.openpty()
        tty.setraw(slave)
        stop = threading.Event()

        def modem():
            while not stop.is_set():
                try:
                    cmd = os.read(master, 4096)
                except OSError:
                    return
                if cmd != b"\r" and not stop.is_set():
                    os.write(master, cmd + reply)
        thread = threading.Thread(target=modem, daemon=True)
        thread.start()
        at = m.WwanAT(os.ttyname(slave))
        try:
            for cmd in ('AT+CGAUTH=0,2,"secretuser","secretpw"', "AT+CIMI", "AT+CRSM=176,12258,0,0,10"):
                with self.assertRaises(m.ATError) as caught:
                    at.require(cmd, 0.3)
                yield str(caught.exception)
        finally:
            stop.set()
            os.write(slave, b"\r")
            thread.join(2)
            at.close()
            os.close(master)
            os.close(slave)

    def test_errors_hold_no_secrets(self):
        for reply in (b"\r\n440110000000001\r\n+CME ERROR: SIM busy 98180000000000000010\r\n",
                      b"\r\n440110000000001 98180000000000000010\r\n", b"\r\nERROR\r\n"):
            texts = list(self.errors(reply))
            self.assertEqual(len(texts), 3)
            for text in texts:
                self.assertNotRegex(text, SECRETS)
                self.assertRegex(text, r"^AT\+[A-Z]+: (rejected|timeout after)")

    def test_the_modems_reason_is_kept(self):
        self.assertIn("SIM busy", next(iter(list(self.errors(b"\r\n+CME ERROR: SIM busy\r\n")))))


if __name__ == "__main__":
    unittest.main()
