# SPDX-License-Identifier: MIT
"""The input method's icon, fcitx5's defaults, and how both start."""
import configparser
import tomllib
import unittest

from fake_at import BASE

ICON = "gemini/input-method:indicator"


def ini(name):
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    config.read_string((BASE / name).read_text())
    return config


class InputMethod(unittest.TestCase):
    def test_the_bar_has_the_icon_first(self):
        config = tomllib.loads((BASE / "noctalia.toml").read_text())
        self.assertEqual(config["bar"]["default"]["end"][0], ICON)
        self.assertIn("gemini/input-method", config["plugins"]["enabled"])
        self.assertIn(ICON, config["widget"])

    def test_the_plugin_is_what_the_bar_names(self):
        plugin = tomllib.loads((BASE / "input-method-plugin.toml").read_text())
        self.assertEqual(f"{plugin['id']}:{plugin['widget'][0]['id']}", ICON)
        self.assertEqual(plugin["widget"][0]["entry"], "indicator.luau")

    def test_the_icon_follows_the_watcher_and_does_not_poll(self):
        script = (BASE / "input-method-indicator.luau").read_text()
        self.assertIn('noctalia.runStream("exec /usr/lib/gemini/ime-watch"', script)
        self.assertNotIn("setUpdateInterval", script)
        self.assertRegex(script, r'\bon = \{ label = "あ"')
        self.assertRegex(script, r'\boff = \{ label = "A"')
        self.assertIn("barWidget.setVisible(false)", script)

    def test_a_click_switches(self):
        script = (BASE / "input-method-indicator.luau").read_text()
        self.assertIn('{ "fcitx5-remote", "-t" }', script[script.index("function onClick()"):])

    def test_one_state_for_all_windows(self):
        self.assertEqual(ini("fcitx5-config")["Behavior"]["ShareInputState"], "All")

    def test_the_switching_keys_stay_fcitx5s_own(self):
        # Zenkaku_Hankaku, which is Fn+Q on the Japanese keyboard, and Ctrl+Space.
        self.assertNotIn("TriggerKeys", (BASE / "fcitx5-config").read_text())
        self.assertRegex((BASE / "gemini-jp.xkb").read_text(), r"<AD01>.*Zenkaku_Hankaku")

    def test_letters_first_then_mozc(self):
        profile = ini("fcitx5-profile")
        self.assertEqual(profile["Groups/0"]["Name"], profile["GroupOrder"]["0"])
        self.assertEqual(profile["Groups/0"]["Default Layout"], "us")
        self.assertEqual(profile["Groups/0/Items/0"]["Name"], "keyboard-us")
        self.assertEqual(profile["Groups/0/Items/1"]["Name"], "mozc")

    def test_the_candidates_are_in_biz_ud(self):
        text = (BASE / "fcitx5-classicui.conf").read_text()
        self.assertRegex(text, r'(?m)^Font="BIZ UDPGothic \d+"$')

    def test_xwayland_stays_off(self):
        # In the file, not as an option: D-Bus and a restart by hand start fcitx5 too.
        self.assertEqual(sorted(ini("fcitx5-config")["Behavior/DisabledAddons"].values()), ["xcb", "xim"])

    def test_only_its_own_autostart_entry_starts_it(self):
        # systemd runs fcitx5's XDG autostart entry; a second start races with it.
        config = tomllib.loads((BASE / "umbriel.toml").read_text())
        self.assertNotIn("fcitx5", " ".join(config["general"]["autostart"]))


if __name__ == "__main__":
    unittest.main()
