# SPDX-License-Identifier: MIT
"""The search order of gnss-mt6797d, with made-up satellites and a made-up place. No hardware, no captures."""
import contextlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import pathlib
import pty
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tty
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("daemon", os.path.join(HERE, "gnss-mt6797d"))
spec = importlib.util.spec_from_loader("daemon", loader)
d = importlib.util.module_from_spec(spec)
loader.exec_module(d)

RADIUS = 26559710.0
NOW = 1798000000.0
PLACE = (48, 12)


def orbit(at, node, along=0.0, tilt=0.0):
    """A circular orbit whose reference time is AT. With no tilt the satellite is then over
    the equator at longitude NODE + ALONG, all in degrees."""
    t = int(d.gps_seconds(at)) // 16 * 16
    week, toe = divmod(t, 604800)
    e = dict.fromkeys(("tgd", "af2", "af1", "af0", "iodc", "iode2", "iode3", "crs", "dn", "cuc", "e", "cus",
                       "cic", "cis", "crc", "w", "omd", "idot"), 0)
    return e | dict(week=week, toe=toe, toc=toe, sa=math.sqrt(RADIUS), m0=math.radians(along),
                    i0=math.radians(tilt), om0=math.radians(node) + d.OMEGA_E * toe)


def constellation(at):
    return {1 + 4 * plane + n: orbit(at, 60 * plane, 90 * n + 15 * plane, 55) for plane in range(6) for n in range(4)}


def listed(search):
    return [tuple(search[i:i + 2]) for i in range(2, len(search), 2)]


def gps(search):
    return [n for n, constellation in listed(search) if constellation == 1]


class Sky(unittest.TestCase):
    def test_highest_first_and_the_ones_below_the_horizon(self):
        orbits = {n: orbit(NOW, lon) for n, lon in ((3, 12 + 180), (7, 12 + 50), (9, 12), (12, 12 - 20), (20, 12 + 40), (21, 12 - 100))}
        up, down = d.sky(orbits, (0.0, 12.0), NOW)
        self.assertEqual(up, [9, 12, 20, 7])
        self.assertEqual(sorted(down), [3, 21])

    def test_an_orbit_of_two_days_ago_still_tells_where_to_look(self):
        # The satellite's angle over the turning Earth after two days, by hand.
        old = NOW - 2 * 86400
        e = orbit(old, 0)
        moved = (math.sqrt(d.MU / RADIUS ** 3) - d.OMEGA_E) * (d.gps_seconds(NOW) - e["week"] * 604800 - e["toe"])
        lon = (math.degrees(moved) + 180) % 360 - 180
        orbits = {5: e, 6: orbit(NOW, lon + 30)}
        self.assertEqual(d.sky(orbits, (0.0, lon), NOW)[0], [5, 6])
        self.assertEqual(d.sky(orbits, (0.0, (lon + 180) % 360), NOW)[1], [6, 5])

    def test_older_orbits_are_not_used(self):
        self.assertEqual(d.sky({5: orbit(NOW - 4 * 86400, 0)}, PLACE, NOW), ([], []))


class List(unittest.TestCase):
    def test_every_satellite_stays_in_the_list(self):
        # The DSP goes silent with a shorter list.
        plain, ordered = d.search_list(), d.search_list([9, 7], [1, 2])
        self.assertEqual(sorted(listed(ordered)), sorted(listed(plain)))
        self.assertEqual(ordered[:2], plain[:2])
        self.assertEqual(gps(ordered)[:3], [9, 7, 3])
        self.assertEqual(gps(ordered)[-2:], [1, 2])
        self.assertEqual(listed(ordered)[32:], listed(plain)[32:])


class Search(unittest.TestCase):
    def setUp(self):
        self.orbits = constellation(NOW)
        self.up = d.sky(self.orbits, PLACE, NOW)[0]
        self.assertGreaterEqual(len(self.up), 4)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_number_order_without_a_place_or_orbits(self):
        self.assertEqual(d.Search(None).update(self.orbits, NOW, 0), d.search_list())
        self.assertEqual(d.Search(PLACE).update({}, NOW, 0), d.search_list())

    def test_in_order_as_soon_as_there_are_orbits(self):
        search = d.Search(PLACE)
        search.update({}, NOW, 0)
        self.assertEqual(gps(search.update(self.orbits, NOW, 20))[:len(self.up)], self.up)

    def test_the_order_does_not_change_all_the_time(self):
        search = d.Search(PLACE)
        first = search.update(self.orbits, NOW, 0)
        self.assertEqual(search.update(self.orbits, NOW + 100, 100), first)

    def test_back_to_number_order_when_the_place_may_be_wrong(self):
        search = d.Search(PLACE)
        search.update(self.orbits, NOW, 0)
        self.assertEqual(search.update(self.orbits, NOW + 121, 121), d.search_list())
        self.assertEqual(search.update(self.orbits, NOW + 122, 122), d.search_list())

    def test_a_fix_ends_the_waiting(self):
        search = d.Search(PLACE)
        first = search.update(self.orbits, NOW, 0)
        search.found(48.2, 11.9)
        self.assertEqual(search.update(self.orbits, NOW + 300, 300), first)

    def test_a_fix_elsewhere_gives_a_new_order(self):
        search = d.Search(PLACE)
        search.update(self.orbits, NOW, 0)
        search.update(self.orbits, NOW + 121, 121)
        search.found(-33.2, 150.9)
        up = d.sky(self.orbits, (-33.0, 151.0), NOW + 130)[0]
        self.assertEqual(gps(search.update(self.orbits, NOW + 130, 130))[:len(up)], up)


class Place(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "place.json")

    def test_only_whole_degrees_are_kept_and_only_for_root(self):
        d.save_place(self.path, d.roughly(48.2345, -11.5678))
        self.assertEqual(json.loads(pathlib.Path(self.path).read_text()), [48, -12])
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(d.load_place(self.path), (48, -12))

    def test_missing_or_damaged(self):
        self.assertIsNone(d.load_place(self.path))
        for text in ("", "{}", "[1]", '["a", 2]', "[95, 0]", "[NaN, 1]", "[true, 1]", "[1, 2, 3]"):
            pathlib.Path(self.path).write_text(text)
            self.assertIsNone(d.load_place(self.path), text)


class Ahead(unittest.TestCase):
    """Getting the orbits ahead of time: with the screen on and over Wi-Fi only."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = pathlib.Path(self.dir.name)
        self.path = str(self.root / "orbits.json")
        self.asked = []

    def ahead(self, screen=True, interface="wlan0", got=None, now=NOW):
        def get(url, now, interface):
            self.asked.append(interface)
            if isinstance(got, Exception):
                raise got
            return got if got is not None else constellation(now)
        return d.fetch_ahead(self.path, "url", now, screen, interface, get)

    def keep(self, orbits, age):
        d.save_orbits(self.path, orbits)
        os.utime(self.path, (NOW - age,) * 2)

    def test_gets_them_with_the_screen_on_and_wifi(self):
        self.assertIn("24 orbits", self.ahead())
        self.assertEqual(self.asked, ["wlan0"])
        self.assertEqual(len(d.load_orbits(self.path, NOW)), 24)

    def test_nothing_with_the_screen_off_or_without_wifi(self):
        self.assertIsNone(self.ahead(screen=False))
        self.assertIsNone(self.ahead(interface=None))
        self.assertEqual(self.asked, [])
        self.assertFalse(os.path.exists(self.path))

    def test_nothing_while_the_kept_ones_last(self):
        self.keep(constellation(NOW), 1800)
        self.assertIsNone(self.ahead())
        self.keep(constellation(NOW), 4000)      # they end 2 h after their time
        self.assertIsNone(self.ahead())
        self.assertEqual(self.asked, [])

    def test_again_before_the_kept_ones_end(self):
        self.keep(constellation(NOW - 3600), 3700)
        self.ahead()
        self.assertEqual(self.asked, ["wlan0"])

    def test_not_again_and_again_when_the_server_has_no_newer_ones(self):
        self.keep(constellation(NOW - 3600), 600)
        self.ahead()
        self.assertEqual(self.asked, [])

    def test_a_few_decoded_ones_do_not_count_as_a_download(self):
        self.keep({3: orbit(NOW, 0)}, 60)
        self.ahead()
        self.assertEqual(self.asked, ["wlan0"])

    def test_older_ones_stay_for_the_search_order(self):
        self.keep({30: orbit(NOW - 86400, 0)}, 86400)
        self.ahead()
        self.assertEqual(len(d.load_orbits(self.path, NOW, d.SKY_AGE)), 25)

    def test_a_failure_changes_nothing(self):
        self.keep({30: orbit(NOW - 86400, 0)}, 86400)
        before = pathlib.Path(self.path).read_bytes()
        self.assertIn("no route", self.ahead(got=OSError("no route")))
        self.assertIn("no orbits", self.ahead(got={}))
        self.assertEqual(pathlib.Path(self.path).read_bytes(), before)

    def test_screen(self):
        for n, (panel, text) in enumerate((("card0-DSI-1", "On"), ("card0-DSI-1", "Off"), ("card0-HDMI-A-1", "On"))):
            (self.root / str(n) / panel).mkdir(parents=True)
            (self.root / str(n) / panel / "dpms").write_text(text + "\n")
        self.assertEqual([d.screen_on(str(self.root / n)) for n in "0123"], [True, False, False, False])

    def test_wifi_is_a_wireless_interface_with_a_default_route(self):
        for name in ("wlan0", "wwan0", "usb0"):
            (self.root / "net" / name).mkdir(parents=True)
        (self.root / "net/wlan0/phy80211").mkdir()
        head = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
        def route(name, to="00000000", mask="00000000", flags="0003"):
            return "%s\t%s\t0100A8C0\t%s\t0\t0\t1024\t%s\t0\t0\t0\n" % (name, to, flags, mask)
        for text, want in (("", None), (route("wwan0"), None), (route("wwan0") + route("wlan0"), "wlan0"),
                           (route("wwan0") + route("wlan0", "0000A8C0", "00FFFFFF"), None)):
            (self.root / "route").write_text(head + text)
            self.assertEqual(d.wifi(str(self.root / "route"), str(self.root / "net")), want)

    def test_of_two_usable_orbits_the_one_that_lasts_longer(self):
        nearest, newest, tomorrow = orbit(NOW - 1800, 0), orbit(NOW + 5400, 0), orbit(NOW + 86400, 0)
        for order in ((nearest, newest, tomorrow), (tomorrow, newest, nearest)):
            text = rinex({9: order[0]}) + "".join(rinex({9: e}).split("HEADER\n")[1] for e in order[1:])
            self.assertEqual(d.rinex_orbits(text, NOW)[9]["toe"], newest["toe"])

    def test_the_download_stays_on_the_interface(self):
        orbits = constellation(time.time())

        class Server(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(rinex(orbits).encode())

            def log_message(self, *_):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Server)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/" % server.server_port
        self.assertEqual(len(d.download_orbits(url, time.time(), "lo")), 24)
        with self.assertRaises(OSError):
            d.download_orbits(url, time.time(), "nothing0")


def scramble(data):
    return bytes((((b ^ 0x59) << 3 | (b ^ 0x59) >> 5) & 0xFF) for b in data)


def epoch(orbits, place, now):
    """One second of the DSP's reports for a receiver at PLACE."""
    rx, t = d.ecef(*place), d.gps_seconds(now) % 604800
    out = d.frame(0xFE28, bytes(8))
    for sv in d.sky(orbits, place, now)[0][:8]:
        travel = 0.075
        for _ in range(5):
            p, _ = d.satellite(orbits[sv], t - travel)
            a = d.OMEGA_E * travel
            p = (p[0] * math.cos(a) + p[1] * math.sin(a), p[1] * math.cos(a) - p[0] * math.sin(a), p[2])
            travel = math.dist(p, rx) / d.C
        units, rest = divmod(t - travel, 1.5)
        chips = rest * 1.023e6
        r = bytearray(57)
        r[1], r[2], r[3], r[6] = sv, 1, 40, 0x40
        for o, v in ((21, int(units)), (25, int(chips))):
            r[o:o + 4] = bytes((v >> 16 & 255, v >> 24 & 255, v & 255, v >> 8 & 255))
        r[29:31] = int(chips % 1 * 65536).to_bytes(2, "little")
        out += d.frame(0xFE29, scramble(r))
    return out + d.frame(0xFE2C, bytes(44))


def rinex(orbits):
    """The orbits as a RINEX 3 navigation file."""
    out = [" " * 60 + "END OF HEADER"]
    for sv, e in orbits.items():
        t = time.strftime("%Y %m %d %H %M %S", time.gmtime(d.GPS_EPOCH + e["week"] * 604800 + e["toc"]))
        rows = [(0, 0, 0, e["m0"]), (0, 0, 0, e["sa"]), (e["toe"], 0, e["om0"], 0), (e["i0"], 0, 0, 0),
                (0, 1, e["week"], 0), (2, 0, 0, 0), (0,)]
        out.append("G%02d %s" % (sv, t) + "%19.12e" % 0 * 3)
        out += ["    " + "".join("%19.12e" % v for v in row) for row in rows]
    return "\n".join(out) + "\n"


class Live(unittest.TestCase):
    """The whole daemon against a made-up device."""

    def run_daemon(self, place, orbits, report, download=None, age=0):
        """Returns (the search lists sent, the output, the kept place, the kept orbits)."""
        with tempfile.TemporaryDirectory() as home:
            files = {n: os.path.join(home, n) for n in ("nmea", "sock", "orbits", "place")}
            d.save_orbits(files["orbits"], orbits)
            os.utime(files["orbits"], (time.time() - age,) * 2)
            if place:
                d.save_place(files["place"], place)
            with open(os.path.join(home, "rinex"), "w") as f:
                f.write(rinex(download or {}))
            fake, dev = pty.openpty()
            tty.setraw(dev)
            tty.setraw(fake)
            proc = subprocess.Popen([sys.executable, "-I", "-B", os.path.join(HERE, "gnss-mt6797d"), "--device", os.ttyname(dev),
                                     "--link", files["nmea"], "--socket", files["sock"], "--orbits", files["orbits"],
                                     "--place", files["place"],
                                     "--assist", "file://" + f.name if download else "off"], stdout=subprocess.PIPE, text=True)
            os.set_blocking(fake, False)
            deframer, lists, end = d.Deframer(), [], time.time() + 3
            tick = time.time() + 1
            while time.time() < end:
                time.sleep(0.05)
                try:
                    lists += [p for i, p in deframer.feed(os.read(fake, 65536)) if i == 0xFE03 and p[0] == 1]
                except BlockingIOError:
                    pass
                if time.time() >= tick:
                    os.write(fake, epoch(orbits, report, time.time()) if report else d.frame(0xFE28, bytes(8)))
                    tick += 1
            proc.send_signal(signal.SIGTERM)
            out, _ = proc.communicate(timeout=5)
            os.close(fake)
            os.close(dev)
            self.assertEqual(proc.returncode, 0, out)
            return lists, out, d.load_place(files["place"]), json.loads(pathlib.Path(files["orbits"]).read_text())

    def test_the_sky_of_the_last_place_is_searched_from_the_start(self):
        # Two days old: good for the order only.
        orbits = constellation(time.time() - 2 * 86400)
        up = d.sky(orbits, PLACE, time.time())[0]
        lists, out, _, _ = self.run_daemon(PLACE, orbits, None)
        self.assertEqual(gps(lists[0])[:3], up[:3])
        self.assertIn("0 orbits kept", out)

    def test_new_orbits_do_not_push_out_the_old_ones(self):
        old = constellation(time.time() - 2 * 86400)
        _, out, _, kept = self.run_daemon(PLACE, old, None, {30: orbit(time.time(), 0)})
        self.assertIn("1 orbits downloaded, 1 used", out)
        self.assertEqual(sorted(map(int, kept)), sorted([*old, 30]))

    def test_no_download_while_the_kept_orbits_are_good(self):
        _, out, _, _ = self.run_daemon(PLACE, constellation(time.time()), None, {30: orbit(time.time(), 0)}, 3500)
        self.assertNotIn("downloaded", out)

    def test_a_first_fix_is_kept_roughly_and_never_told(self):
        orbits = constellation(time.time())
        lists, out, place, _ = self.run_daemon(None, orbits, (48.2345, 11.5678))
        self.assertIn("first fix", out)
        self.assertEqual(place, (48, 12))
        self.assertEqual(lists[0], d.search_list())
        self.assertNotEqual(lists[-1], d.search_list())
        self.assertNotRegex(out, "48|11.5")


if __name__ == "__main__":
    unittest.main()
