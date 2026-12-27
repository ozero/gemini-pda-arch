#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build the station RAM root from a retained soak RAM root.

Keeps the parent's binaries, libraries, keys, keymap and Wi-Fi firmware;
replaces its bounded session scripts with this directory's initramfs/ files;
adds the Wi-Fi, gemini-lid and, on the station, leds-aw9120 and regulator-haptic modules under lib/modules/<release>/ and, from TOOLS, the static
backlight-policy and power-status binaries (built from their .c files), the static ALSA tools and their alsa/
configuration (from build-alsa-tools.sh); gives Fn+B and Fn+N no console action, since backlight-policy
uses them for brightness. Writes a newc archive with zero timestamps, compressed with
xz (CRC32, the check the kernel's unpacker takes; one thread, so the output is
reproducible). gzip, as the parent has, left too little of boot2's 16 MiB for the perf
kernel: the static binaries share most of their code, which xz finds and gzip's window
doesn't (8.26 MB gzip, 3.66 MB xz, 2026-11-07).

With --public the parent must be release/build-parent.sh's, holding no keys or firmware.
init, inittab and profile come from release/, and the SSH, audio and display scripts and the
station's tools are left out: that RAM root only starts the card and offers a small shell.

usage: build-station-initramfs.py [--public] PARENT_INITRAMFS MODULES TOOLS RELEASE OUTPUT
(MODULES: colon-separated .ko paths, each kept under its own name)
"""
import hashlib
import lzma
import struct
import runpy
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
parse_newc = runpy.run_path(
    str(HERE/'tools/validate-emmc-initramfs.py'))['parse_newc']

# The parent's session scripts and logger, replaced or not needed here.
DROP = {'init', 'etc/inittab', 'etc/passwd', 'etc/shells', 'bin/usb-auth',
        'bin/reboot', 'bin/reboot-dispatch.env', 'bin/admin-shell',
        'bin/console-status', 'bin/kmsg-capture', 'bin/kmsg-seal', 'bin/x-record'}
DIR, FILE, CHR, LNK = 0o040000, 0o100000, 0o020000, 0o120000
KEY_B, KEY_N, K_HOLE = 48, 49, 0x0200
KEY_1, K_CONS = 2, 0x0500
# The kernel opens /dev/console from the archive before init mounts devtmpfs.
CONSOLE = ('dev/console', CHR | 0o600, (5, 1))


def newc(entries):
    out = bytearray()
    for ino, (name, mode, data) in enumerate(entries + [('TRAILER!!!', 0, b'')], 1):
        raw = name.encode() + b'\0'
        rdev = CONSOLE[2] if (name, mode) == CONSOLE[:2] else (0, 0)
        fields = [ino if name != 'TRAILER!!!' else 0, mode, 0, 0, 1, 0, len(data), 0, 0, *rdev,
                  len(raw), 0]
        out += b'070701' + b''.join(b'%08x' % f for f in fields) + raw
        out += bytes(-len(out) % 4)
        out += data
        out += bytes(-len(out) % 4)
    return bytes(out + bytes(-len(out) % 512))


def quiet_brightness_keys(keymap):
    """In the busybox bkeymap, set AltGr (Fn) + B and + N to K_HOLE."""
    assert keymap[:7] == b'bkeymap'
    flags = keymap[7:263]
    altgr = 2
    assert flags[altgr]
    offset = 263 + 256 * sum(1 for t in range(altgr) if flags[t])
    table = list(struct.unpack('<128H', keymap[offset:offset + 256]))
    # Fn+B was the hex digit B for typed code input, Fn+N the letter n.
    assert (table[KEY_B], table[KEY_N]) == (0x0915, 0x0b6e), (hex(table[KEY_B]), hex(table[KEY_N]))
    table[KEY_B] = table[KEY_N] = K_HOLE
    return keymap[:offset] + struct.pack('<128H', *table) + keymap[offset + 256:]


def console_switch_keys(keymap):
    """In the busybox bkeymap, Ctrl+Alt+1 to 0 pick consoles 1 to 10 (no F-keys on the Gemini)."""
    assert keymap[:7] == b'bkeymap'
    flags = keymap[7:263]
    ctrl_alt = 4 | 8
    assert flags[ctrl_alt]
    offset = 263 + 256 * sum(1 for t in range(ctrl_alt) if flags[t])
    table = list(struct.unpack('<128H', keymap[offset:offset + 256]))
    assert table[KEY_1:KEY_1 + 10] == [K_HOLE] * 10, [hex(v) for v in table[KEY_1:KEY_1 + 10]]
    table[KEY_1:KEY_1 + 10] = [K_CONS + n for n in range(10)]
    return keymap[:offset] + struct.pack('<128H', *table) + keymap[offset + 256:]


def main(parent, modules, tools, release, output, public=False):
    ram = parse_newc(Path(parent).read_bytes())
    drop = set() if public else DROP
    missing = drop - set(ram)
    assert not missing, ('parent lacks', sorted(missing))
    files = {n: (m.mode, m.data) for n, m in ram.items() if n not in drop}
    needed = ['bin/busybox', 'bin/console-unicode-mode', 'etc/gemini-us.bkeymap']
    needed += [] if public else ['bin/dropbear', 'lib/firmware/mediatek/mt6797',
                                 'etc/dropbear/host_key', 'root/.ssh/authorized_keys']
    for name in needed:
        assert name in files, ('parent lacks', name)
    if public:
        private = [n for n, (mode, _) in files.items() if not mode & DIR and
                   n.startswith(('lib/', 'etc/dropbear', 'etc/wpa', 'root/'))]
        assert not private, ('a public parent holds', private)
    src = HERE/'initramfs'
    first = HERE/'release' if public else src
    files['init'] = (FILE | 0o755, (first/'init').read_bytes())
    files['etc/inittab'] = (FILE | 0o644, (first/'inittab').read_bytes())
    files['etc/profile'] = (FILE | 0o644, (first/'profile').read_bytes())
    files['etc/passwd'] = (FILE | 0o644, b'root:x:0:0:root:/root:/bin/sh\n')
    files['etc/shells'] = (FILE | 0o644, b'/bin/sh\n')
    files['bin/console-shell'] = (FILE | 0o755, (src/'console-shell').read_bytes())
    files['bin/setterm'] = (FILE | 0o755, (src/'setterm').read_bytes())
    files['bin/flash-boot'] = (FILE | 0o755, (HERE.parent/'packages/gemini-boot/flash-boot').read_bytes())
    if public:
        files['bin/remote-shell'] = (FILE | 0o755, (first/'remote-shell').read_bytes())
    if not public:
        files['bin/usb-ssh'] = (FILE | 0o755, (src/'usb-ssh').read_bytes())
        files['bin/audio-start'] = (FILE | 0o755, (src/'audio-start').read_bytes())
        files['bin/display-start'] = (FILE | 0o755, (src/'display-start').read_bytes())
        files['bin/arecord'] = (LNK | 0o777, b'aplay')
        for d in ['usr', 'usr/share']:
            files.setdefault(d, (DIR | 0o755, b''))
        alsa = Path(tools)/'alsa'
        assert (alsa/'alsa.conf').is_file(), ('tools lack', alsa)
        for path in [alsa, *sorted(alsa.rglob('*'))]:
            name = 'usr/share/alsa/' + str(path.relative_to(alsa)) if path != alsa else 'usr/share/alsa'
            files[name] = (DIR | 0o755, b'') if path.is_dir() else (FILE | 0o644, path.read_bytes())
    for tool in ['backlight-policy'] if public else ['backlight-policy', 'power-status', 'amixer', 'aplay']:
        data = (Path(tools)/tool).read_bytes()
        # An empty or foreign binary here would boot, and only fail at init's respawn.
        assert data[:4] == b'\x7fELF' and data[4] == 2 and data[18:20] == b'\xb7\x00', ('not an arm64 ELF', tool)
        files['bin/' + tool] = (FILE | 0o755, data)
    # wireless-regdb's signed database, for cfg80211's country rules.
    for name in ['regulatory.db', 'regulatory.db.p7s']:
        files['lib/firmware/' + name] = (FILE | 0o644, (Path(tools)/name).read_bytes())
    mode, keymap = files['etc/gemini-us.bkeymap']
    files['etc/gemini-us.bkeymap'] = (mode, console_switch_keys(quiet_brightness_keys(keymap)))
    # The calibration record is copied from nvdata into RAM at boot, never carried.
    files.pop('lib/firmware/mediatek/mt6797/WIFI.storage', None)
    for d in (['card', 'newroot'] if public else ['mnt', 'mnt/data', 'nvdata']) + ['tmp', 'lib/modules', 'lib/modules/' + release]:
        files[d] = (DIR | 0o755, b'')
    for module in modules.split(':'):
        files['lib/modules/%s/%s' % (release, Path(module).name)] = (FILE | 0o644, Path(module).read_bytes())
    assert 'dev/console' not in files
    files[CONSOLE[0]] = (CONSOLE[1], b'')
    for name in files:
        parent_dir = name.rpartition('/')[0]
        assert not parent_dir or files.get(parent_dir, (0,))[0] & DIR, ('no directory for', name)
    archive = newc(sorted((n, mode, d) for n, (mode, d) in files.items()))
    data = subprocess.run(['xz', '--format=xz', '--check=crc32', '-9e', '--threads=1', '-c'],
                          check=True, capture_output=True, input=archive).stdout
    assert lzma.decompress(data) == archive
    # The archive is checked with the parent's parser, which reads gzip.
    back = parse_newc(subprocess.run(['gzip', '-n', '-9', '-c'], check=True, capture_output=True,
                                     input=archive).stdout)
    assert {n: (m.mode, m.data) for n, m in back.items()} == files
    assert (back[CONSOLE[0]].rdevmajor, back[CONSOLE[0]].rdevminor) == CONSOLE[2]
    Path(output).write_bytes(data)
    print('%s  %s  %d bytes, %d members' % (hashlib.sha256(data).hexdigest(), output, len(data), len(files)))


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--public']
    if len(args) != 5:
        sys.exit(__doc__)
    main(*args, public='--public' in sys.argv[1:])
