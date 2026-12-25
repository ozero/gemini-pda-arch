#!/bin/sh
# SPDX-License-Identifier: MIT
# Builds the base of the public boot image's RAM root, and its tools: busybox, the signed
# regulatory database, Linux's default keymap adapted to the Gemini, and two small programs
# of ours compiled here. It holds no keys, no firmware and no SSH.
#
# Alpine's root archive is pinned by its SHA-256. The packages come from the same Alpine
# release through apk, which checks them against the keys in that archive; they are not
# pinned, because Alpine deletes a package when it replaces it. OUT/packages.txt records the
# versions used. Runs on an aarch64 Linux host with sudo, network, python3 and cpio.
# Usage: build-parent.sh WORKDIR
# Output: WORKDIR/out/parent-initramfs.img, WORKDIR/out/tools/, WORKDIR/out/packages.txt
set -eu
umask 022
here=$(cd "$(dirname "$0")" && pwd)
image=$(cd "$here/.." && pwd)
work=$1
archive=alpine-minirootfs-3.22.8-aarch64.tar.gz
sha256=36091efacd083c1cf5a8c837272530bff4fc72db1fbfdef559f52de0d890bca4
# generate-console-keymap.py refuses anything but this exact file, by its SHA-256.
keymap_url=https://raw.githubusercontent.com/torvalds/linux/v7.1/drivers/tty/vt/defkeymap.c_shipped

mkdir -p "$work"
cd "$work"
[ -f "$archive" ] || curl -fsSLO "https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/aarch64/$archive"
echo "$sha256  $archive" | sha256sum -c --quiet -
[ -f defkeymap.c_shipped ] || curl -fsSLO "$keymap_url"

sudo rm -rf --one-file-system root
mkdir root
sudo tar -xzpf "$archive" -C root
sudo cp -L /etc/resolv.conf root/etc/resolv.conf
sudo cp "$image/backlight-policy.c" "$image/tools/console-unicode-mode.c" root/tmp/
# apk and gcc need nothing from /proc or /dev here but /dev/null.
# Rootless container user namespaces refuse mknod; bind the host's /dev/null then.
if [ ! -e root/dev/null ]; then
	if ! sudo mknod -m 666 root/dev/null c 1 3 2>/dev/null; then
		sudo touch root/dev/null
		sudo mount --bind /dev/null root/dev/null
	fi
fi
sudo chroot root /bin/sh -euc '
	apk add -q --no-progress --no-cache busybox-static gcc linux-headers musl-dev wireless-regdb
	gcc -static -O2 -s -Wall -Wextra -Werror -fno-ident -o /tmp/backlight-policy /tmp/backlight-policy.c
	gcc -static -Os -s -std=c11 -Wall -Wextra -Werror -fno-ident \
		-o /tmp/console-unicode-mode /tmp/console-unicode-mode.c'

rm -rf stage out
mkdir -p stage/bin stage/dev stage/etc stage/lib/firmware stage/proc stage/run stage/sys out/tools
install -d -m 700 stage/root
sudo chroot root apk info -v 2>/dev/null | grep -E '^(busybox-static|gcc|linux-headers|musl|wireless-regdb)-' |
	LC_ALL=C sort > out/packages.txt
printf 'root:x:0:\n' > stage/etc/group
python3 -I "$image/tools/generate-console-keymap.py" \
	--source defkeymap.c_shipped --output stage/etc/gemini-us.bkeymap
install -m 755 root/bin/busybox.static stage/bin/busybox
install -m 755 root/tmp/console-unicode-mode stage/bin/
install -m 755 root/tmp/backlight-policy out/tools/
install -m 644 root/lib/firmware/regulatory.db root/lib/firmware/regulatory.db.p7s out/tools/

find stage -exec touch -h -d @0 {} +
(cd stage && find . | sed 's,^\./,,' | LC_ALL=C sort |
	cpio --quiet -o -H newc --reproducible --owner=+0:+0) |
	gzip -n -9 > out/parent-initramfs.img
cat out/packages.txt
sha256sum out/parent-initramfs.img
