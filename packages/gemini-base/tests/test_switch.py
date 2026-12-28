# SPDX-License-Identifier: MIT
"""4G on and off, the settings of each SIM, the background service and its state file."""
import argparse
import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import fake_at
from fake_at import IIJ_A, IIJ_D, POVO, RAKUTEN, SECRETS, Clock, FakeAT

m = fake_at.load_modem()
V1 = {"apn": "rakuten.jp", "auth": 0, "user": "", "password": "", "erat": "3,4", "auto": True}
OWN = {"label": "", "apn": "own.example", "auth": 2, "user": "secretuser", "password": "secretpw"}


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.up = False
        self.clock = Clock()
        self.output = io.StringIO()
        for name, value in {
                "time": self.clock, "PROFILE": self.dir / "modem.json",
                "OPTIONS": self.dir / "modem-options.json", "LOCK": self.dir / "lock",
                "WANT": self.dir / "want", "STATE": self.dir / "run" / "mobile-data.json",
                "AT_PORT": str(self.dir / "port"), "WwanAT": lambda path: self.at,
                "configure_interface": lambda ipv4, dns: setattr(self, "up", True),
                "teardown_interface": self.teardown, "is_connected": lambda: self.up,
                "enable_daemon": lambda: None, "require_root": lambda: None}.items():
            patch = mock.patch.object(m, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        (self.dir / "port").touch()
        self.at = FakeAT([RAKUTEN])
        self.addCleanup(self.check_no_secrets)
        for redirect in (contextlib.redirect_stdout, contextlib.redirect_stderr):
            context = redirect(self.output)
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def teardown(self):
        self.at.log.append("teardown")
        self.up = False

    def check_no_secrets(self):
        self.assertNotRegex(self.output.getvalue(), SECRETS)
        if m.STATE.exists():
            self.assertNotRegex(m.STATE.read_text(), SECRETS)

    def config(self):
        return json.loads(m.PROFILE.read_text())

    def state(self):
        return json.loads(m.STATE.read_text())

    def off(self, *sims, **more):
        """A modem with SIMS that was never on, and the settings so far."""
        self.at = FakeAT(sims, **more)


class On(Case):
    def test_on_remembers_after_success(self):
        self.assertEqual(m.switch_on(), {"result": "connected", "operator": "Rakuten", "apn": "rakuten.jp"})
        self.assertEqual([s["apn"] for s in self.config()["sims"].values()], ["rakuten.jp"])
        self.assertTrue(self.config()["auto"])
        self.assertEqual(self.state(), {"state": "connected", "bars": 5, "operator": "Rakuten", "reason": ""})
        m.switch_off()
        with mock.patch.object(m.Carriers, "decide", side_effect=AssertionError("not needed")):
            self.assertEqual(m.switch_on()["result"], "connected")

    def test_state_file_can_be_read_by_the_user(self):
        m.switch_on()
        self.assertEqual(m.STATE.stat().st_mode & 0o777, 0o644)

    def test_on_while_connected_changes_nothing(self):
        m.switch_on()
        self.at.log.clear()
        self.assertEqual(m.switch_on(), {"result": "connected", "operator": "Rakuten", "apn": "rakuten.jp"})
        self.assertEqual(self.at.log, [])

    def test_on_failure_remembers_nothing(self):
        self.off(RAKUTEN, registers=lambda apn, auth: False)
        self.at.rsrp = 25
        self.assertEqual(m.switch_on(), {"result": "failed", "reason": "no-signal", "apn": "rakuten.jp", "bars": 3})
        self.assertEqual((self.config()["sims"], self.config()["auto"]), ({}, True))
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("failed", "no-signal"))
        self.assertFalse(self.at.radio)

    def test_swapped_sim_never_uses_the_old_settings(self):
        m.switch_on()
        m.switch_off()
        self.off(IIJ_D)
        result = m.switch_on()
        self.assertEqual((result["result"], result["plmn"], result["operator"]), ("choose", "44010", "IIJ"))
        self.assertEqual(result["candidates"][0]["apn"], "iijmio.jp")
        self.assertEqual(len(result["candidates"]), 21)
        self.assertFalse([cmd for cmd in self.at.log if "rakuten.jp" in cmd])
        self.assertFalse(self.at.radio)
        self.assertNotIn("AT+EGTYPE=4", self.at.log)
        self.assertEqual((self.state()["state"], self.up), ("choose", False))

    def test_legacy_is_used_for_its_operator(self):
        m.PROFILE.write_text(json.dumps(V1 | {"apn": "iijmio.jp", "auth": 1}))
        self.off(IIJ_D)
        self.assertEqual(m.switch_on()["apn"], "iijmio.jp")
        self.assertEqual(self.at.auth, 1)
        self.assertNotIn("legacy", self.config())

    def test_legacy_does_not_win_over_the_sim(self):
        m.PROFILE.write_text(json.dumps(V1 | {"apn": "uqmobile.jp"}))
        self.off(POVO)
        self.assertEqual(m.switch_on()["apn"], "povo.jp")
        self.assertFalse([cmd for cmd in self.at.log if "uqmobile" in cmd])

    def test_on_with_a_modem_that_stopped_answering(self):
        m.switch_on()
        m.write_state("failed", "Rakuten", reason="modem")
        self.at.log.clear()
        self.assertEqual(m.switch_on()["result"], "connected")
        self.assertIn("AT+CFUN=0", self.at.log)

    def test_what_an_earlier_connection_left_is_removed(self):
        self.up = True
        self.off(IIJ_A)
        m.switch_on()
        self.assertFalse(self.up)
        self.assertLess(self.at.index("teardown"), self.at.index("AT+CFUN=1"))

    def test_an_unexpected_error_leaves_the_radio_off(self):
        with mock.patch.object(m, "attach", side_effect=KeyError("x")), self.assertRaises(KeyError):
            m.switch_on()
        self.assertFalse(self.at.radio)

    def test_legacy_of_another_carrier_is_not_used(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.off(IIJ_A)
        self.assertEqual(m.switch_on()["result"], "choose")
        self.assertEqual(self.config()["legacy"]["apn"], "rakuten.jp")

    def test_the_last_sims_name_is_not_shown_for_a_new_one(self):
        m.switch_on()
        m.switch_off()
        self.off(IIJ_D)
        shown = []
        real = m.write_state
        with mock.patch.object(m, "write_state", lambda *a, **k: (shown.append(a), real(*a, **k))):
            m.switch_on()
        self.assertNotIn("Rakuten", [word for args in shown for word in args])

    def test_group_on_the_sim_decides(self):
        self.off(POVO)
        self.assertEqual(m.switch_on()["apn"], "povo.jp")

    def test_no_sim(self):
        self.off(None)
        self.assertEqual(m.switch_on()["reason"], "no-sim")
        self.assertEqual(self.state()["state"], "no-sim")
        self.assertTrue(self.config()["auto"])

    def test_pin(self):
        self.off("PIN")
        self.assertEqual(m.switch_on()["reason"], "pin")
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("failed", "pin"))

    def test_japanese_name_on_the_sim_is_not_shown(self):
        self.off(fake_at.sim("440100000000005", "98180000000000000050", spn_raw="0180697D5929"))
        self.assertEqual(m.switch_on()["operator"], "44010")

    def test_missing_port(self):
        (self.dir / "port").unlink()
        self.assertEqual(m.switch_on()["reason"], "modem")

    def test_damaged_config(self):
        m.PROFILE.write_bytes(b"")
        for action in (m.switch_on, m.switch_list, m.switch_forget, lambda: m.switch_use({"sim": "x"} | OWN)):
            self.assertEqual(action()["reason"], "config")
        self.assertEqual((m.PROFILE.read_bytes(), self.at.log), (b"", []))

    def test_off_works_with_a_damaged_config(self):
        self.off(RAKUTEN, radio=True)
        m.PROFILE.write_bytes(b"")
        self.assertEqual(m.switch_off()["reason"], "config")
        self.assertFalse(self.at.radio)
        self.assertEqual(m.PROFILE.read_bytes(), b"")


class Use(Case):
    def test_choice_after_settings_from_before(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.off(IIJ_D)
        result = self.choose()
        self.assertEqual(m.switch_use({"sim": result["sim"]} | result["candidates"][0])["result"], "connected")

    def test_choice_from_the_first_list(self):
        self.off(IIJ_D)
        result = m.switch_list()
        self.assertEqual(m.switch_use({"sim": result["sim"]} | result["candidates"][0])["result"], "connected")

    def choose(self):
        result = m.switch_on()
        self.assertEqual(result["result"], "choose")
        return result

    def test_choice_is_remembered(self):
        self.off(IIJ_D)
        result = self.choose()
        got = m.switch_use({"sim": result["sim"]} | result["candidates"][0])
        self.assertEqual(got, {"result": "connected", "operator": "IIJmio (type D)", "apn": "iijmio.jp"})
        m.switch_off()
        self.assertEqual(m.switch_on()["apn"], "iijmio.jp")

    def test_own_settings_get_a_name(self):
        self.off(IIJ_D)
        sim = self.choose()["sim"]
        self.assertEqual(m.switch_use({"sim": sim} | OWN)["operator"], "IIJ")
        self.assertEqual(self.at.sent("AT+CGAUTH=0"), ['AT+CGAUTH=0,2,"secretuser","secretpw"'])

    def test_use_checks_the_sim(self):
        self.off(IIJ_D, IIJ_A)
        result = self.choose()
        got = m.switch_use({"sim": result["sim"]} | result["candidates"][0])
        self.assertEqual((got["result"], got["reason"]), ("failed", "changed"))
        self.assertNotIn("AT+EGTYPE=4", self.at.log)
        self.assertFalse(self.at.radio)

    def test_chap_then_pap(self):
        self.off(IIJ_D, registers=lambda apn, auth: auth == 1)
        result = self.choose()
        self.assertEqual(result["candidates"][0]["auth"], 3)
        self.assertEqual(m.switch_use({"sim": result["sim"]} | result["candidates"][0])["result"], "connected")
        self.assertEqual([cmd.split(",")[1] for cmd in self.at.sent("AT+CGAUTH=0")], ["2", "1"])
        self.assertEqual([s["auth"] for s in self.config()["sims"].values()], [1])

    def test_the_sim_is_checked_before_pap(self):
        # The third start of the radio, for PAP, finds another card.
        self.off(IIJ_D, IIJ_D, IIJ_A, registers=lambda apn, auth: False)
        result = self.choose()
        got = m.switch_use({"sim": result["sim"]} | result["candidates"][0])
        self.assertEqual((got["reason"], len(self.at.sent("AT+CGAUTH=0"))), ("changed", 1))

    def test_one_login_type_is_tried_once(self):
        self.off(IIJ_D, registers=lambda apn, auth: False)
        m.switch_use({"sim": self.choose()["sim"]} | OWN)
        self.assertEqual(len(self.at.sent("AT+CGAUTH=0")), 1)

    def test_failed_change_keeps_the_old_one(self):
        m.switch_on()
        before = self.config()["sims"]
        self.at.registers = lambda apn, auth: apn == "rakuten.jp"
        got = m.switch_use({"sim": m.switch_list()["sim"]} | OWN)
        self.assertEqual((got["reason"], got["apn"]), ("no-signal", "own.example"))
        self.assertEqual(self.config()["sims"], before)


class NetworkMode(Case):
    """AT+ERAT, in a file of its own: for every SIM and every connection."""
    def options(self):
        return json.loads(m.OPTIONS.read_text())

    def used(self):
        return self.at.sent("AT+ERAT=")[-1]

    def test_default_writes_no_file(self):
        m.switch_on()
        self.assertEqual(self.used(), "AT+ERAT=3,4")
        self.assertFalse(m.OPTIONS.exists())

    def test_the_file_is_used_for_every_connection(self):
        m.OPTIONS.write_text('{"erat": "6,4"}')
        m.switch_on()
        self.assertEqual(self.used(), "AT+ERAT=6,4")
        self.off(IIJ_D)
        self.up = False
        sim = m.switch_on()["sim"]
        m.switch_use({"sim": sim} | OWN)
        self.assertEqual(self.used(), "AT+ERAT=6,4")
        m.switch_use({"sim": sim} | OWN | {"apn": "other.example"})
        self.assertEqual(self.used(), "AT+ERAT=6,4")
        self.assertEqual(self.options(), {"erat": "6,4"})

    def test_without_the_file_it_is_the_default_again(self):
        m.OPTIONS.write_text('{"erat": "6,4"}')
        m.switch_on()
        m.OPTIONS.unlink()
        self.off(RAKUTEN)
        self.up = False
        m.switch_on()
        self.assertEqual(self.used(), "AT+ERAT=3,4")

    def test_a_damaged_file_does_not_stop_mobile_data(self):
        for text in ("{", "[]", '{"erat": 6}', '{"erat": "3,4\\r\\nAT+CFUN=1,1"}', '{"erat": ""}', "\udc80"):
            m.OPTIONS.write_text(text, errors="surrogateescape")
            self.off(RAKUTEN)
            self.up = False
            self.assertEqual(m.switch_on()["result"], "connected", text)
            self.assertEqual(self.used(), "AT+ERAT=3,4")
            self.assertIn("modem-options.json", self.output.getvalue())
            self.output.truncate(0)
            self.assertEqual(m.OPTIONS.read_text(errors="surrogateescape"), text)

    def test_a_value_from_before_moves_to_the_file(self):
        m.PROFILE.write_text(json.dumps(V1 | {"erat": "6,4"}))
        m.switch_on()
        self.assertEqual((self.used(), self.options()), ("AT+ERAT=6,4", {"erat": "6,4"}))

    def test_a_value_of_the_sim_moves_to_the_file_with_a_choice(self):
        self.off(IIJ_D)
        sim = m.switch_on()["sim"]
        m.switch_use({"sim": sim} | OWN)
        data = self.config()
        data["sims"][sim]["erat"] = "6,4"
        m.PROFILE.write_text(json.dumps(data))
        m.switch_use({"sim": sim} | OWN | {"apn": "other.example"})
        self.assertEqual((self.used(), self.options()), ("AT+ERAT=6,4", {"erat": "6,4"}))

    def test_the_file_wins_over_a_value_from_before(self):
        m.PROFILE.write_text(json.dumps(V1 | {"erat": "6,4"}))
        m.OPTIONS.write_text('{"erat": "3"}')
        m.switch_on()
        self.assertEqual((self.used(), self.options()), ("AT+ERAT=3", {"erat": "3"}))

    def test_a_value_of_another_carrier_is_not_taken(self):
        m.PROFILE.write_text(json.dumps(V1 | {"apn": "other.example", "erat": "6,4"}))
        m.switch_on()
        self.assertEqual(self.used(), "AT+ERAT=3,4")
        self.assertFalse(m.OPTIONS.exists())

    def test_the_file_can_be_read_by_the_user_and_keeps_what_else_it_has(self):
        m.OPTIONS.write_text('{"erat": "6,4", "note": "mine"}')
        m.switch(lambda: m.connect_sim(erat="3,4"))
        self.assertEqual(self.options(), {"erat": "3,4", "note": "mine"})
        self.assertEqual(m.OPTIONS.stat().st_mode & 0o777, 0o644)

    def test_a_value_that_does_not_connect_is_not_kept(self):
        self.off(RAKUTEN, registers=lambda apn, auth: False)
        self.assertEqual(m.switch(lambda: m.connect_sim(erat="0"))["reason"], "no-signal")
        self.assertFalse(m.OPTIONS.exists())


class ListAndForget(Case):
    def test_list_while_connected_keeps_the_link(self):
        m.switch_on()
        self.at.log.clear()
        result = m.switch_list()
        self.assertEqual((result["result"], [p["apn"] for p in result["candidates"]]), ("choose", ["rakuten.jp"]))
        self.assertTrue({"AT+CFUN=0", "AT+CGACT=0,0", "teardown"}.isdisjoint(self.at.log))
        self.assertEqual((self.up, self.state()["state"]), (True, "connected"))

    def test_list_while_off_stays_off(self):
        m.switch_on()
        m.switch_off()
        self.assertEqual(m.switch_list()["plmn"], "44011")
        self.assertFalse(self.at.radio)
        self.assertEqual((self.state()["state"], self.config()["auto"]), ("off", False))

    def test_list_that_fails_while_off_stays_off(self):
        for card, reason in ((None, "no-sim"), ("PIN", "pin")):
            m.switch_on()
            m.switch_off()
            self.off(card)
            self.assertEqual(m.switch_list()["reason"], reason)
            self.assertEqual(self.state()["state"], "off")
            self.off(RAKUTEN)

    def test_list_that_fails_while_connected_keeps_the_state(self):
        m.switch_on()
        self.at.command = mock.Mock(side_effect=m.ATError("AT+CRSM: timeout after 5s"))
        self.assertEqual(m.switch_list()["reason"], "modem")
        self.assertEqual((self.up, self.state()["state"]), (True, "connected"))

    def test_list_gives_way(self):
        seen = []
        with mock.patch.object(m, "start_sim", lambda at, stop_check=None: seen.append(stop_check)), \
                mock.patch.object(m, "read_sim", side_effect=m.NoSim("x")):
            m.switch_list()
        self.assertEqual(seen, [m.wanted])

    def test_forget(self):
        m.switch_on()
        self.assertEqual(m.switch_forget(), {"result": "forgotten"})
        self.assertEqual(self.config()["sims"], {})


class Off(Case):
    def test_off(self):
        m.switch_on()
        self.at.log.clear()
        self.assertEqual(m.switch_off(), {"result": "off"})
        self.assertEqual(self.at.log, ["AT+CGACT=0,0", "teardown", "AT+CFUN=0"])
        self.assertFalse(self.config()["auto"])
        self.assertEqual(self.state(), {"state": "off", "bars": None, "operator": "Rakuten", "reason": ""})

    def test_off_interrupts_on(self):
        self.interrupt(m.switch_on)

    def test_off_interrupts_the_service(self):
        m.PROFILE.write_text(json.dumps(V1))

        def on():
            m.daemon_step(m.Memory())
            return {"reason": "interrupted"}
        self.interrupt(on)

    def interrupt(self, on):
        trying = threading.Event()

        asked = []

        def registers(apn, auth):
            asked.append(apn)
            trying.set()
            end = time.monotonic() + 5
            while not m.wanted() and time.monotonic() < end:
                time.sleep(0.005)
            return False
        self.off(RAKUTEN, registers=registers)
        self.written = []
        real = m.write_state

        def write(state, operator="", bars=None, reason=""):
            self.written.append((state, reason))
            real(state, operator, bars, reason)
        patch = mock.patch.object(m, "write_state", write)
        patch.start()
        self.addCleanup(patch.stop)
        results = []
        thread = threading.Thread(target=lambda: results.append(on()))
        thread.start()
        self.assertTrue(trying.wait(5))
        begin = time.monotonic()
        self.assertEqual(m.switch_off(), {"result": "off"})
        self.assertLess(time.monotonic() - begin, 5)
        thread.join(5)
        self.assertEqual(results[0]["reason"], "interrupted")
        self.assertLessEqual(len(asked), 2)  # one look at the network, not 90 seconds of them
        self.assertNotIn(("failed", "interrupted"), self.written)
        self.assertEqual((self.state()["state"], self.config()["auto"], self.at.radio), ("off", False, False))

    def test_a_modem_that_does_not_answer(self):
        m.switch_on()
        self.at.command = mock.Mock(side_effect=m.ATError("AT+CGACT: timeout after 10s"))
        self.assertEqual(m.switch_off()["reason"], "modem")
        self.assertFalse(self.up)
        self.assertFalse(self.config()["auto"])


class Daemon(Case):
    def setUp(self):
        super().setUp()
        self.memory = m.Memory()

    def step(self, times=1):
        for _ in range(times):
            pause = m.daemon_step(self.memory)
            if pause is not None:
                self.clock.sleep(pause)
        return pause

    def test_boot_connects(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.step()
        self.assertEqual((self.up, self.state()["state"]), (True, "connected"))

    def test_no_sim_is_retried_but_choose_is_not(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.off(None)
        self.step()
        self.assertEqual(self.state()["state"], "no-sim")
        tries = len(self.at.sent("AT+CFUN=1"))
        self.step(3)
        self.assertEqual(len(self.at.sent("AT+CFUN=1")), tries)
        self.step(15)
        self.assertGreater(len(self.at.sent("AT+CFUN=1")), tries)

        self.off(IIJ_A)
        self.step(15)
        self.assertEqual((self.state()["state"], len(self.at.sent("AT+CFUN=1"))), ("choose", 1))

    def test_pin_is_not_tried_again(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.off("PIN")
        self.step(20)
        self.assertEqual((self.state()["reason"], len(self.at.sent("AT+CFUN=1"))), ("pin", 1))

    def test_a_wrong_clock_does_not_end_the_wait(self):
        for card in (IIJ_A, "PIN"):
            m.PROFILE.write_text(json.dumps(V1))
            m.STATE.unlink(missing_ok=True)
            self.memory = m.Memory()
            self.off(card)
            with mock.patch.object(m, "save_settings", lambda data: None):
                os.utime(m.PROFILE, (4e9, 4e9))  # saved before the clock was set back
                self.step(20)
            self.assertEqual(len(self.at.sent("AT+CFUN=1")), 1)

    def test_a_choice_after_the_switch_asked_is_waited_for(self):
        self.off(IIJ_A)
        m.switch_on()
        os.utime(m.PROFILE, (4e9, 4e9))
        self.at.log.clear()
        self.step(20)
        self.assertEqual(self.at.log, [])

    def test_a_modem_that_stops_answering_is_shown(self):
        m.switch_on()
        self.at.command = mock.Mock(side_effect=m.ATError("AT+CEREG?: timeout after 5s"))
        self.step(5)
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("failed", "modem"))
        del self.at.command
        self.step(4)
        self.assertEqual(self.state()["state"], "connected")

    def test_settings_are_read_under_the_lock(self):
        # Read before it, an "off" in between would be undone.
        free = []
        real = m.modem_store.load

        def load(path):
            with contextlib.suppress(BlockingIOError), m.Lock(blocking=False):
                free.append(path)
            return real(path)
        with mock.patch.object(m.modem_store, "load", load):
            self.step(2)
            m.switch_on()
            self.step(2)
        self.assertEqual(free, [])

    def test_a_choice_by_the_user_ends_the_wait(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.off(IIJ_A)
        self.step()
        self.at.log.clear()
        os.utime(m.PROFILE, ns=(m.PROFILE.stat().st_mtime_ns + 10**9,) * 2)
        self.step()
        self.assertEqual(len(self.at.sent("AT+CFUN=1")), 1)

    def test_a_failure_of_the_switch_is_not_repeated_at_once(self):
        self.off(RAKUTEN, registers=lambda apn, auth: False)
        m.switch_on()
        self.at.log.clear()
        self.step(3)
        self.assertEqual(self.at.log, [])
        self.step(15)
        self.assertTrue(self.at.sent("AT+CFUN=1"))

    def test_boot_with_off_stops_the_radio_once(self):
        m.PROFILE.write_text(json.dumps(V1 | {"auto": False}))
        self.off(RAKUTEN, radio=True)
        self.step(4)
        self.assertEqual((self.at.log, self.at.radio), (["AT+CFUN?", "AT+CFUN=0"], False))
        self.assertEqual(self.state()["state"], "off")

    def test_a_dead_modem_is_logged_once_while_off(self):
        m.PROFILE.write_text(json.dumps(V1 | {"auto": False}))
        answer, broken = self.at.answer, [True]
        self.at.answer = lambda cmd: (False, "ERROR") if broken[0] else answer(cmd)
        self.step(6)
        self.assertEqual(self.output.getvalue().count("failed:"), 1)
        broken[0] = False
        self.step()
        self.assertEqual(self.state()["state"], "off")
        broken[0] = True
        self.memory.radio_checked = False
        self.step(3)
        self.assertEqual(self.output.getvalue().count("failed:"), 2)

    def test_a_dead_modem_is_logged_at_every_try_while_on(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.at.answer = lambda cmd: (False, "ERROR")
        self.step()
        self.clock.now += 61
        self.step()
        self.assertEqual(self.output.getvalue().count("failed:"), 2)

    def test_first_start_without_settings_is_off(self):
        self.step(2)
        self.assertEqual(self.state()["state"], "off")
        self.assertFalse(m.PROFILE.exists())

    def test_damaged_config_is_left_alone(self):
        m.PROFILE.write_bytes(b"")
        self.step(3)
        self.assertEqual((self.state()["state"], self.state()["reason"], self.at.log), ("failed", "config", []))
        self.assertEqual(m.PROFILE.read_bytes(), b"")

    def test_no_port(self):
        (self.dir / "port").unlink()
        m.STATE.parent.mkdir()
        m.STATE.write_text("{}")
        begin = self.clock.now
        while self.step() is not None:
            self.assertLess(self.clock.now - begin, 200)
        self.assertGreaterEqual(self.clock.now - begin, 180)
        self.assertFalse(m.STATE.exists())

    def test_port_that_goes_away(self):
        self.step()
        (self.dir / "port").unlink()
        self.assertIsNotNone(self.step(40))
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("failed", "modem"))

    def test_signal_is_read_every_30_seconds(self):
        m.switch_on()
        self.at.log.clear()
        self.at.rsrp = 20
        self.step(7)
        self.assertEqual(self.state()["bars"], 2)
        self.assertEqual(len(self.at.sent("AT+CESQ")), 3)
        self.assertFalse(self.at.sent("AT+CFUN"))

    def test_lost_network_is_shown_and_then_reconnected(self):
        m.switch_on()
        self.at.registers = lambda apn, auth: False
        self.step()
        self.assertEqual((self.state()["state"], self.up), ("connecting", True))
        self.at.log.clear()
        self.step(3)
        self.assertFalse(self.up)
        self.at.registers = lambda apn, auth: True
        self.step(20)
        self.assertEqual((self.state()["state"], self.up), ("connected", True))

    def test_a_short_loss_does_not_reconnect(self):
        m.switch_on()
        self.at.registers = lambda apn, auth: False
        self.step()
        self.at.registers = lambda apn, auth: True
        self.at.log.clear()
        self.step(5)
        self.assertEqual((self.state()["state"], self.at.sent("AT+CFUN")), ("connected", []))

    def test_busy_port_is_left_alone(self):
        m.PROFILE.write_text(json.dumps(V1))
        with m.Lock():
            self.step(3)
        self.assertEqual(self.at.log, [])

    def test_stop(self):
        m.PROFILE.write_text(json.dumps(V1))
        self.off(RAKUTEN, registers=lambda apn, auth: False)
        m.daemon_step(self.memory, stop_check=lambda: True)
        self.assertNotIn("AT+EGTYPE=4", self.at.log)


class CommandLine(Case):
    def connect(self, **more):
        return m.cmd_connect(argparse.Namespace(**({
            "apn": None, "auth": 0, "user": "", "password": "", "password_stdin": False, "erat": None,
            "timeout": 90.0} | more)))

    def test_connect_with_an_apn(self):
        self.off(IIJ_D)
        self.assertEqual(self.connect(apn="iijmio.jp", auth=2, user="secretuser", password="secretpw"), 0)
        self.assertEqual([(s["apn"], s["label"]) for s in self.config()["sims"].values()],
                         [("iijmio.jp", "IIJmio (type D)")])

    def test_connect_without_one(self):
        self.assertEqual(self.connect(), 0)
        self.assertIn("connected: Rakuten, apn=rakuten.jp", self.output.getvalue())

    def test_connect_with_a_network_mode(self):
        self.connect()
        self.assertEqual(self.connect(erat="6,4"), 0)  # also when it's connected
        self.assertEqual(self.at.sent("AT+ERAT="), ["AT+ERAT=3,4", "AT+ERAT=6,4"])
        self.assertEqual(json.loads(m.OPTIONS.read_text()), {"erat": "6,4"})
        with self.assertRaises(m.ModemError):
            self.connect(erat="3,4\r\nAT+CFUN=1,1")

    def test_no_sim_asks_for_no_restart(self):
        self.off(None)
        self.assertEqual(self.connect(), 1)
        self.assertNotIn("restart", self.output.getvalue())

    def test_connect_names_the_choices(self):
        self.off(IIJ_D)
        self.assertEqual(self.connect(), 1)
        self.assertIn("gemini modem setup", self.output.getvalue())

    def test_disconnect(self):
        m.switch_on()
        self.assertEqual(m.cmd_disconnect(argparse.Namespace()), 0)
        self.assertFalse(self.up)

    def test_status_shows_no_login(self):
        self.off(IIJ_D)
        self.connect(apn="iijmio.jp", auth=2, user="secretuser", password="secretpw")
        with mock.patch.object(m, "iface_ipv4", return_value=[]), \
                mock.patch.object(m, "default_routes", return_value=[]), \
                mock.patch.object(m, "resolved_active", return_value=False):
            self.assertEqual(m.cmd_status(argparse.Namespace()), 0)
        self.assertIn("mobile data: connected", self.output.getvalue())
        self.assertIn("SIM settings: IIJmio (type D), apn=iijmio.jp", self.output.getvalue())
        self.assertIn("network mode (ERAT): 3,4", self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
