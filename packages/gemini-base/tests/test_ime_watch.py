# SPDX-License-Identifier: MIT
"""ime-watch: the input method's state as lines, one at the start and one for each change."""
import os
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

from fake_at import BASE

# Each call takes the next line of "replies"; "-" is a call that fails.
BUSCTL = '''#!/bin/sh
echo "$*" >>"$FAKE/calls"
reply=$(head -n 1 "$FAKE/replies")
sed -i 1d "$FAKE/replies"
[ "$reply" != - ] || { echo "Call failed: no such name" >&2; exit 1; }
echo "$reply"
'''
MONITOR = '''#!/bin/sh
printf '%s\\n' "$@" >"$FAKE/monitor"
cat "$FAKE/signals"
'''
SIGNAL = "signal time=1.5 sender=:1.18 -> destination=(null destination) serial=2 path=/StatusNotifierItem; " \
         "interface=org.kde.StatusNotifierItem; member=NewIcon\n"


class ImeWatch(unittest.TestCase):
    def watch(self, *replies, detail=""):
        with tempfile.TemporaryDirectory() as name:
            fake = Path(name)
            for tool, text in (("busctl", BUSCTL), ("dbus-monitor", MONITOR)):
                (fake / tool).write_text(text)
                (fake / tool).chmod(0o755)
            (fake / "replies").write_text("".join(f"{reply}\n" for reply in replies))
            (fake / "signals").write_text((SIGNAL + detail) * len(replies))
            env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "FAKE": name}
            done = subprocess.run(["sh", BASE / "ime-watch"], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(done.stderr, "")
            self.calls = (fake / "calls").read_text().splitlines()
            self.monitor = (fake / "monitor").read_text().splitlines()
        return done.stdout.split()

    def test_the_states(self):
        self.assertEqual(self.watch("i 1", "i 2", "i 1"), ["off", "on", "off", "none"])

    def test_no_window_has_the_keyboard(self):
        self.assertEqual(self.watch("i 0"), ["off", "none"])

    def test_only_changes_are_told(self):
        self.assertEqual(self.watch("i 1", "i 1", "i 2", "i 2"), ["off", "on", "none"])

    def test_the_input_method_starts_later_and_ends(self):
        self.assertEqual(self.watch("-", "i 1", "-"), ["none", "off", "none"])

    def test_an_answer_it_does_not_know(self):
        self.assertEqual(self.watch("s hello"), ["none"])

    def test_the_lines_of_a_signal_do_not_ask_again(self):
        self.watch("i 1", detail='   string "org.fcitx.Fcitx5"\n   string ""\n')
        self.assertEqual(len(self.calls), 1)

    def test_asking_does_not_start_it_and_does_not_hang(self):
        self.watch("i 1")
        self.assertIn("--auto-start=no", self.calls[0])
        # fcitx5 has its name about 2 s before it answers, and longer while the session starts.
        self.assertIn("--timeout=25", self.calls[0])

    def test_it_listens_to_two_signals_only(self):
        self.watch("i 1")
        rules = [line for line in self.monitor if line.startswith("type=")]
        self.assertEqual(len(rules), 2)
        self.assertIn("member='NewIcon'", rules[0])
        self.assertIn("member='NameOwnerChanged'", rules[1])
        self.assertIn("arg0='org.fcitx.Fcitx5'", rules[1])
        # dbus-broker gives a monitor none of the bus's own signals when the rule names the sender.
        self.assertIn("interface='org.freedesktop.DBus'", rules[1])
        self.assertNotIn("sender=", rules[1])

    def test_it_ends_after_its_reader(self):
        # Noctalia ignores SIGPIPE, and so does what it starts; restarted, it left the old one behind.
        with tempfile.TemporaryDirectory() as name:
            fake = Path(name)
            endless = "#!/bin/sh\nwhile :; do echo 'signal time=1'; sleep 0.05; done 2>/dev/null\n"
            for tool, text in (("busctl", BUSCTL), ("dbus-monitor", endless)):
                (fake / tool).write_text(text)
                (fake / tool).chmod(0o755)
            (fake / "replies").write_text("i 1\ni 2\n")
            env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "FAKE": name}
            watch = subprocess.Popen(["sh", BASE / "ime-watch"], env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, restore_signals=False, start_new_session=True)
            try:
                self.assertEqual(watch.stdout.readline(), b"off\n")
                watch.stdout.close()
                watch.wait(timeout=5)
            finally:
                try:
                    os.killpg(watch.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                watch.wait()


if __name__ == "__main__":
    unittest.main()
