# SPDX-License-Identifier: MIT
"""The mobile data page: its behavior without a terminal, and once in a real one."""
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

from fake_at import BASE
from modem_carriers import Carriers

loader = importlib.machinery.SourceFileLoader("modem_setup", str(BASE / "modem-setup"))
setup = importlib.util.module_from_spec(importlib.util.spec_from_loader("modem_setup", loader))
loader.exec_module(setup)

C = Carriers.load(BASE)
KEY = "0123456789abcdef" * 2
OFF = {"state": "off", "bars": None, "operator": "Rakuten", "reason": ""}
ON = {"state": "connected", "bars": 4, "operator": "Rakuten", "reason": ""}
CHOOSE = {"result": "choose", "sim": KEY, "operator": "IIJ", "plmn": "44010",
          "candidates": C.decide("44010", "", "IIJ")[1]}
CONNECTED = {"result": "connected", "operator": "Rakuten", "apn": "rakuten.jp"}


def failed(reason, apn="", bars=None):
    return {"result": "failed", "reason": reason, "apn": apn, "bars": bars}


class Page(unittest.TestCase):
    def open(self, state):
        self.now = 100.0
        self.calls = []
        self.app = setup.App(lambda word, request=None: self.calls.append((word, request)), state,
                             clock=lambda: self.now)
        return self.app

    def text(self, width=73, height=20):
        return "\n".join(self.app.lines(width, height))

    def keys(self, *keys):
        for key in keys:
            if key.isupper() and len(key) > 1:
                self.app.key(key)
            else:
                for ch in key:
                    self.app.key(ch)

    def pick(self, label):
        """Move to the line with LABEL and press Enter."""
        for _ in range(60):
            if next(line for line in self.app.lines(73, 40) if line.startswith(" >")).strip("> ").startswith(label):
                return self.app.key("ENTER")
            self.app.key("DOWN")
        self.fail(f"no line {label!r} in\n{self.text(73, 40)}")


class Switch(Page):
    def test_main_page(self):
        self.open(OFF)
        self.assertRegex(self.text(), r"^ Mobile data +off\n")
        self.assertIn("SIM: Rakuten (last used)", self.text())
        self.assertIn(" > Turn on", self.text())
        self.open(ON)
        self.assertRegex(self.text(), r"^ Mobile data +connected\n")
        self.assertIn(" > Turn off", self.text())

    def test_on_success_closes(self):
        app = self.open(OFF)
        app.key("ENTER")
        self.assertEqual(self.calls, [("on", None)])
        self.now += 12
        self.assertIn("12 s", self.text())
        self.assertIn("You can close this window; it goes on.", self.text())
        app.reply(CONNECTED)
        self.assertIn("Connected: Rakuten", self.text())
        self.assertFalse(app.done)
        self.now += 1.1
        app.poll(ON)
        self.assertTrue(app.done)

    def test_off_closes(self):
        app = self.open(ON)
        app.key("ENTER")
        app.reply({"result": "off"})
        self.assertIn("Mobile data is off", self.text())
        self.now += 1.1
        app.poll(OFF)
        self.assertEqual((self.calls, app.done), ([("off", None)], True))

    def test_off_while_connecting(self):
        app = self.open(OFF)
        app.key("ENTER")
        self.pick("Turn off")
        self.assertEqual([word for word, _ in self.calls], ["on", "off"])
        self.assertIn("Switching off", self.text())

    def test_reopened_while_connecting(self):
        app = self.open({"state": "connecting", "bars": None, "operator": "Rakuten", "reason": ""})
        self.assertIn("Connecting to Rakuten", self.text())
        self.assertEqual(self.calls, [])
        app.poll(ON)
        self.assertIn("Connected: Rakuten", self.text())
        self.now += 1.1
        app.poll(ON)
        self.assertTrue(app.done)

    def test_reopened_while_connecting_then_failed(self):
        app = self.open({"state": "connecting", "bars": None, "operator": "Rakuten", "reason": ""})
        app.poll({"state": "failed", "bars": None, "operator": "", "reason": "no-signal"})
        self.assertIn("No connection after 90 s", self.text())
        self.pick("Try again")
        self.assertEqual(self.calls, [("on", None)])

    def test_opened_after_a_failure(self):
        self.open({"state": "no-sim", "bars": None, "operator": "", "reason": ""})
        self.assertIn("No SIM found", self.text())
        self.pick("Try again")
        self.assertEqual(self.calls, [("on", None)])
        self.open({"state": "choose", "bars": None, "operator": "IIJ", "reason": ""})
        self.app.key("ENTER")
        self.assertEqual(self.calls, [("list", None)])

    def test_no_state_file(self):
        self.open({})
        self.assertIn("Close", self.text())

    def test_escape_closes(self):
        for state in (OFF, ON):
            app = self.open(state)
            app.key("ESC")
            self.assertTrue(app.done)

    def test_the_main_page_follows_the_state(self):
        app = self.open(ON)
        app.poll(OFF)
        self.assertIn(" > Turn on", self.text())


class Failures(Page):
    def test_failure_stays_open(self):
        for reason, words in {
                "no-sim": "No SIM found. If you just put it in, restart the Gemini.",
                "pin": "This SIM asks for a PIN, which is not supported here.",
                "no-signal": "No connection after 90 s. Out of reach, or the wrong connection.",
                "modem": "The modem does not answer. Restart the Gemini.",
                "config": "Cannot read /etc/gemini/modem.json.", "changed": "The SIM was changed. Try again.",
                "interrupted": "Stopped by another switch."}.items():
            app = self.open(OFF)
            app.key("ENTER")
            app.reply(failed(reason))
            self.now += 60
            app.poll(OFF)
            self.assertIn(words, " ".join(self.text().split()))
            self.assertFalse(app.done)
            self.pick("Try again")
            self.assertEqual(self.calls, [("on", None)] * 2)

    def test_what_was_tried(self):
        app = self.open(OFF)
        app.key("ENTER")
        app.reply(failed("no-signal", "iijmio.jp", 3))
        self.assertIn("Tried: iijmio.jp", self.text())
        self.assertIn("Signal: 3 of 5", self.text())

    def test_try_again_repeats_the_choice(self):
        app = self.open(OFF)
        app.key("ENTER")
        app.reply(CHOOSE)
        app.key("ENTER")
        app.reply(failed("no-signal", "iijmio.jp"))
        self.pick("Try again")
        self.assertEqual(self.calls[1], self.calls[2])
        app.reply(failed("changed"))
        self.pick("Try again")
        self.assertEqual(self.calls[3], ("on", None))

    def test_an_unknown_answer(self):
        for answer in ({}, {"result": "?"}, failed("new-reason"), {"result": "choose"}, []):
            app = self.open(OFF)
            app.key("ENTER")
            app.reply(answer)
            self.assertIn("Try again", self.text())


class Choose(Page):
    def choose(self):
        app = self.open(OFF)
        app.key("ENTER")
        app.reply(CHOOSE)
        return app

    def test_choose_filter_and_use(self):
        app = self.choose()
        self.assertIn("Choose the plan of this SIM (440-10)", self.text())
        self.keys("mineo")
        self.assertIn("mineo-d.jp", self.text())
        self.assertNotIn("iijmio.jp", self.text())
        app.key("ENTER")
        wanted = next(c for c in CHOOSE["candidates"] if c["apn"] == "mineo-d.jp")
        self.assertEqual(self.calls[1], ("use", {"sim": KEY} | wanted))
        self.assertIn("Connecting to mineo (docomo)", self.text())

    def test_by_hand_stays_when_nothing_matches(self):
        self.choose()
        self.keys("zzz")
        self.assertIn(" > Enter it by hand", self.text())
        self.app.key("BACKSPACE")
        self.assertIn("Search: zz", self.text())

    def test_change_asks_for_the_list(self):
        app = self.open(ON)
        self.pick("Change connection")
        self.assertEqual(self.calls, [("list", None)])
        app.reply(CHOOSE)
        self.keys("x", "ESC")
        self.assertIn("Choose the plan", self.text())
        self.keys("ESC")
        self.assertIn(" > Turn off", self.text())
        self.assertEqual(len(self.calls), 1)

    def test_no_candidates(self):
        app = self.open(OFF)
        app.key("ENTER")
        app.reply(CHOOSE | {"candidates": [], "plmn": "99999"})
        self.assertIn("999-99", self.text())
        self.assertIn("APN", self.text())

    def test_six_digit_operator(self):
        app = self.open(OFF)
        app.key("ENTER")
        app.reply(CHOOSE | {"plmn": "310260"})
        self.assertIn("(310-260)", self.text())


class ByHand(Page):
    def by_hand(self):
        app = self.open(OFF)
        app.key("ENTER")
        app.reply(CHOOSE)
        self.pick("Enter it by hand")
        return app

    def test_own_settings(self):
        self.by_hand()
        self.keys("own.example", "ENTER", "me", "ENTER", "secretpw", "ENTER")
        self.assertNotIn("secretpw", self.text())
        self.assertIn("********", self.text())
        self.assertIn("PAP or CHAP", self.text())
        self.pick("Connect")
        self.assertEqual(self.calls[1], ("use", {"sim": KEY, "label": "", "apn": "own.example", "auth": 3,
                                                 "user": "me", "password": "secretpw"}))

    def test_login_type(self):
        self.by_hand()
        self.keys("a", "DOWN", "DOWN", "DOWN")
        self.assertIn("None", self.text())
        self.keys("RIGHT", "RIGHT")
        self.pick("Connect")
        self.assertEqual(self.calls[1][1]["auth"], 1)

    def test_no_login_is_the_default(self):
        self.by_hand()
        self.keys("a")
        self.pick("Connect")
        self.assertEqual(self.calls[1][1]["auth"], 0)

    def test_what_cannot_be_typed(self):
        self.by_hand()
        self.keys('a"é\n\x1b b', "BACKSPACE")
        self.pick("Connect")
        self.assertEqual(self.calls[1][1]["apn"], "a")

    def test_an_apn_is_needed(self):
        self.by_hand()
        self.pick("Connect")
        self.assertEqual(len(self.calls), 1)

    def test_long_values(self):
        self.by_hand()
        self.keys("a" * 150)
        self.assertTrue(all(len(line) <= 40 for line in self.app.lines(40, 10)))
        self.pick("Connect")
        self.assertEqual(self.calls[1][1]["apn"], "a" * 100)


class Sizes(Page):
    def every_page(self):
        yield self.open(OFF)
        yield self.open(ON)
        yield self.open({})
        app = self.open(OFF)
        app.key("ENTER")
        yield app
        for reason in setup.FAILURES:
            app.reply(failed(reason, "a-long.access-point.example", 3))
            yield app
        app.reply(CHOOSE)
        yield app
        for _ in range(12):
            app.key("DOWN")
        yield app
        self.pick("Enter it by hand")
        yield app

    def test_small_window(self):
        for app in self.every_page():
            for width, height in ((40, 10), (20, 4), (73, 18), (10, 2), (1, 1)):
                lines = app.lines(width, height)
                self.assertLessEqual(len(lines), height)
                self.assertLessEqual(max(map(len, lines)), width)
                if width >= 20:
                    self.assertEqual(sum(line.startswith(" >") for line in lines), 1, (width, height, lines))

    def test_resize_while_choosing(self):
        app = self.open(OFF)
        app.key("ENTER")
        app.reply(CHOOSE)
        self.keys("o", "DOWN", "DOWN")
        before = next(line for line in app.lines(73, 20) if line.startswith(" >"))
        app.key("RESIZE")
        after = next(line for line in app.lines(40, 8) if line.startswith(" >"))
        self.assertEqual(after.split()[:2], before.split()[:2])
        self.assertIn("Search: o", "\n".join(app.lines(73, 20)))


class Terminal(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        (self.dir / "state").write_text(json.dumps(OFF))
        self.switch(f"cat >/dev/null; echo '{json.dumps(CONNECTED)}'")

    def switch(self, body):
        path = self.dir / "switch"
        path.write_text(f'#!/bin/sh\necho "$1" >>"{self.dir}/log"\n{body}\n')
        path.chmod(0o755)

    def start(self):
        env = {"PATH": os.environ["PATH"], "TERM": "xterm", "XDG_RUNTIME_DIR": str(self.dir), "LANG": "C.UTF-8",
               "GEMINI_MODEM_SWITCH": str(self.dir / "switch"), "GEMINI_MOBILE_DATA_STATE": str(self.dir / "state")}
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, "-B", str(BASE / "modem-setup")], env)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 73, 0, 0))
        self.addCleanup(os.close, fd)
        return pid, fd

    def read(self, fd, until=None, timeout=8):
        """What the page draws, until UNTIL is in it, or until it ends."""
        data, end = b"", time.monotonic() + timeout
        while time.monotonic() < end and (until is None or until not in data):
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    data += os.read(fd, 65536)
                except OSError:
                    break
        if until is not None:
            self.assertIn(until, data)
        return data

    def code(self, pid, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                return os.waitstatus_to_exitcode(status)
            time.sleep(0.02)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        self.fail("the page did not end")

    def test_real_terminal(self):
        pid, fd = self.start()
        self.read(fd, b"Turn on")
        os.write(fd, b"\r")
        self.assertIn(b"Connected: Rakuten", self.read(fd))
        self.assertEqual(self.code(pid), 0)
        self.assertEqual((self.dir / "log").read_text(), "on\n")

    def test_arrows_and_escape(self):
        pid, fd = self.start()
        self.read(fd, b"Turn on")
        os.write(fd, b"\x1bOB\x1bOB\r")  # down, down: Close
        self.read(fd)
        self.assertEqual(self.code(pid), 0)
        self.assertFalse((self.dir / "log").exists())

    def test_a_switch_that_breaks(self):
        self.switch("echo sudo: a password is required >&2; exit 1")
        pid, fd = self.start()
        self.read(fd, b"Turn on")
        os.write(fd, b"\r")
        self.read(fd, b"does not answer")
        os.write(fd, b"\x1b")
        self.read(fd)
        self.assertEqual(self.code(pid), 0)

    def test_the_request_goes_to_the_switch(self):
        answer = CHOOSE | {"candidates": CHOOSE["candidates"][:1]}
        (self.dir / "answer").write_text(json.dumps(answer))
        self.switch(f'if [ "$1" = use ]; then cat >"{self.dir}/request"; else cat "{self.dir}/answer"; fi')
        pid, fd = self.start()
        self.read(fd, b"Turn on")
        os.write(fd, b"\r")
        self.read(fd, b"Choose the plan")
        os.write(fd, b"\r")
        self.read(fd, b"does not answer")  # this switch gives no answer to "use"
        os.write(fd, b"\x1b")
        self.read(fd)
        self.code(pid)
        self.assertEqual(json.loads((self.dir / "request").read_text()), {"sim": KEY} | CHOOSE["candidates"][0])

    def test_closing_the_window_does_not_stop_the_switch(self):
        self.switch(f'sleep 0.5; echo finished >>"{self.dir}/log"')
        pid, fd = self.start()
        self.read(fd, b"Turn on")
        os.write(fd, b"\r")
        self.read(fd, b"You can close")
        os.killpg(pid, signal.SIGHUP)
        self.code(pid)
        end = time.monotonic() + 5
        log = self.dir / "log"
        while not (log.exists() and "finished" in log.read_text()) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(log.read_text(), "on\nfinished\n")

    def test_second_window_exits(self):
        with open(self.dir / "gemini-mobile-data.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            pid, fd = self.start()
            self.assertNotIn(b"Turn on", self.read(fd))
            self.assertEqual(self.code(pid), 0)

    def test_without_a_terminal(self):
        result = subprocess.run([sys.executable, "-B", BASE / "modem-setup"], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("terminal", result.stderr)

    def test_its_line_in_gemini_help(self):
        text = (BASE / "modem-setup").read_text()
        self.assertRegex(text, r"(?m)^# gemini-summary: .+$")
        self.assertRegex(text, r"(?m)^# gemini-usage: gemini modem setup$")


if __name__ == "__main__":
    unittest.main()
