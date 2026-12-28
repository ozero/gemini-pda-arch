# SPDX-License-Identifier: MIT
"""That the package, the desktop defaults and the plugin fit together."""
import re
import subprocess
import tomllib
import unittest

from fake_at import BASE

PKGBUILD = (BASE / "PKGBUILD").read_text()
LIBRARY = ("modem_carriers.py", "modem_store.py", "carriers.json", "carrier-hints.json")
FILES = (*LIBRARY, "carriers.LICENSE", "modem-switch", "modem-setup", "sudoers-modem",
         "mobile-data-plugin.toml", "mobile-data-indicator.luau",
         "input-method-plugin.toml", "input-method-indicator.luau", "ime-watch",
         "fcitx5-config", "fcitx5-profile", "fcitx5-classicui.conf")
ICON = "gemini/mobile-data:indicator"


class Package(unittest.TestCase):
    def test_every_file_is_a_source_and_installed(self):
        script = f'''srcdir=/nowhere; set +u; . "{BASE}/PKGBUILD"; printf '%s\\n' "${{source[@]}}"; echo; '''
        script += '''echo "${#source[@]} ${#sha256sums[@]}"; printf '%s\\n' "${backup[@]}"; echo "${license[*]}"'''
        text = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
        sources, rest = text.split("\n\n", 1)
        package = PKGBUILD[PKGBUILD.index("package()"):]
        for name in FILES:
            self.assertIn(name, sources.splitlines())
            self.assertIn(name, package)
        counts = rest.split("\n")[0].split()
        self.assertEqual(counts[0], counts[1])
        self.assertIn("etc/sudoers.d/21-gemini-modem", rest)
        self.assertIn("Apache-2.0", rest)

    def test_the_bar_has_the_icon(self):
        config = tomllib.loads((BASE / "noctalia.toml").read_text())
        self.assertEqual(config["bar"]["default"]["end"], ["gemini/input-method:indicator", ICON, "network", "bluetooth", "volume", "battery"])
        self.assertEqual(config["plugins"]["enabled"], ["gemini/gnss", "gemini/mobile-data", "gemini/input-method"])
        self.assertEqual(config["widget"][ICON], {"scale": config["widget"]["network"]["scale"]})

    def test_the_plugin_is_what_the_bar_names(self):
        plugin = tomllib.loads((BASE / "mobile-data-plugin.toml").read_text())
        self.assertEqual(f"{plugin['id']}:{plugin['widget'][0]['id']}", ICON)
        self.assertEqual(plugin["widget"][0]["entry"], "indicator.luau")

    def test_the_plugin_knows_every_state(self):
        script = (BASE / "mobile-data-indicator.luau").read_text()
        modem = (BASE / "mt6797-modem.py").read_text()
        states = set(re.findall(r'write_state\("([a-z-]+)"', modem))
        self.assertEqual(states, {"off", "connecting", "connected", "failed", "choose", "no-sim"})
        for state in states:
            self.assertRegex(script, rf'(\["{state}"\]|\b{state}\b) = \{{')

    def test_the_page_is_not_ended_by_noctalia(self):
        # With a callback, Noctalia kills the command after 5 s, and after 60 s at most.
        script = (BASE / "mobile-data-indicator.luau").read_text()
        self.assertEqual(script.count("runAsync("), 1)
        self.assertIn('noctalia.runAsync({ "foot", "--app-id=gemini-mobile-data", "gemini", "modem", "setup" })',
                      script)

    def test_the_page_opens_above_other_windows(self):
        # Noctalia's settings fill the screen as a floating window, and hide every tiled one.
        config = tomllib.loads((BASE / "umbriel.toml").read_text())
        rules = {rule["match"]["app_id"]: rule for rule in config["window_rule"]}
        self.assertTrue(rules["^gemini-mobile-data$"]["default_floating"])


if __name__ == "__main__":
    unittest.main()
