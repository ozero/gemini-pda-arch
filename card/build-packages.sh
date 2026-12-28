#!/bin/bash
# SPDX-License-Identifier: MIT
# Build this project's packages and the pacman repository that gemini-install and the Gemini's
# own updates use, on an aarch64 Linux host.
# usage: sudo build-packages.sh CACHE_DIR OUTPUT_DIR [PACKAGE...]
#   PACKAGE   directories under packages/; all of them by default. The list of OUTPUT_DIR/repo
#             takes in what is there already, and gemini-boot's image the linux-gemini there.
#
# OUTPUT_DIR/repo holds the packages with gemini.db and gemini.files, to publish as they are.
# OUTPUT_DIR/sources holds each package's recipe with every source it used, and those of BusyBox
# in the boot image, for the licenses that ask for them. sign-release.sh signs the result.
#
# They are built by makepkg as nobody, in an Arch Linux ARM root in CACHE_DIR: the official
# archive, checked with gpgv against install/archlinuxarm.asc, upgraded from its repositories.
# The root is kept between runs. Nothing here touches a device.
set -euo pipefail

FINGERPRINT=68B3537F39A313B3E574D06777193F152BDBE6A6
URL=http://os.archlinuxarm.org/os/ArchLinuxARM-aarch64-latest.tar.gz
# In this order: mpv builds against libplacebo, gemini-boot holds linux-gemini, and gemini-base
# depends on the rest.
ALL=(ttf-biz-ud-gothic umbriel noctalia libplacebo mpv libva-v4l2-request libcamera gnss-mt6797d linux-gemini gemini-boot gemini-base)

[ "$#" -ge 2 ] || { sed -n '5,7p' "$0" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "build-packages: run as root" >&2; exit 2; }
[ "$(uname -m)" = aarch64 ] || { echo "build-packages: needs an aarch64 host" >&2; exit 2; }
# The mounts below end with this namespace, so nothing is left mounted under CACHE_DIR.
if [ -z "${BUILD_PACKAGES_NS:-}" ]; then
	exec env BUILD_PACKAGES_NS=1 unshare --mount --propagation private "$0" "$@"
fi
here=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$1"
cache=$(cd "$1" && pwd)
out=$2
shift 2
list=()
for name in "${ALL[@]}"; do
	[ "$#" -gt 0 ] && [[ " $* " != *" $name "* ]] || list+=("$name")
done
[ "$#" -eq 0 ] || [ "$#" -eq "${#list[@]}" ] || { echo "build-packages: not all of these are packages: $*" >&2; exit 2; }
mkdir -p "$out/repo" "$out/sources"
out=$(cd "$out" && pwd)
root=$cache/root

if [ ! -e "$root/.ready" ]; then
	[ ! -e "$root" ] || { echo "build-packages: $root is incomplete; remove it first" >&2; exit 1; }
	tarball=$cache/${URL##*/}
	curl -fsSL --retry 3 -C - -o "$tarball" "$URL"
	curl -fsSL --retry 3 -o "$tarball.sig" "$URL.sig"
	keys=$(mktemp -d)
	gpg -q --homedir "$keys" --batch --import "$here/install/archlinuxarm.asc" 2>/dev/null
	gpg -q --homedir "$keys" --batch --export "$FINGERPRINT" >"$keys/key.gpg"
	gpgv -q --keyring "$keys/key.gpg" "$tarball.sig" "$tarball" 2>"$keys/log" ||
		{ cat "$keys/log" >&2; echo "build-packages: signature check failed" >&2; exit 1; }
	rm -rf "$keys"
	mkdir "$root"
	bsdtar -xpf "$tarball" -C "$root" --exclude './boot/*' \
		--exclude './usr/lib/modules/*' --exclude './usr/lib/firmware/*'
	touch "$root/.ready"
fi
mount --bind "$root" "$root"
mount -t proc proc "$root/proc"
# A local linux-gemini checkout for offline/container builds: git insteadOf
# maps the PKGBUILD's GitHub URL to a bare copy inside the target root.
if [ -n "${GEMINI_LOCAL_LINUX_REPO:-}" ]; then
	command -v git >/dev/null 2>&1 || { echo "build-packages: GEMINI_LOCAL_LINUX_REPO needs git" >&2; exit 1; }
	[ -d "$GEMINI_LOCAL_LINUX_REPO/.git" ] || { echo "build-packages: not a git checkout: $GEMINI_LOCAL_LINUX_REPO" >&2; exit 1; }
	rm -rf "$root/var/tmp/gemini-pda-linux.git"
	git clone -q --bare "$GEMINI_LOCAL_LINUX_REPO" "$root/var/tmp/gemini-pda-linux.git"
	printf '[url "file:///var/tmp/gemini-pda-linux.git"]\n\tinsteadOf = https://github.com/ixoo/gemini-pda-linux.git\n' \
		>"$root/etc/gitconfig"
fi
prebuilt_inside=
if [ -n "${GEMINI_PREBUILT_KERNEL:-}" ]; then
	[ -d "$GEMINI_PREBUILT_KERNEL" ] || { echo "build-packages: no prebuilt kernel: $GEMINI_PREBUILT_KERNEL" >&2; exit 1; }
	rm -rf "$root/var/tmp/prebuilt-linux"
	mkdir -p "$root/var/tmp/prebuilt-linux"
	cp -a "$GEMINI_PREBUILT_KERNEL/." "$root/var/tmp/prebuilt-linux/"
	chmod -R a+rX "$root/var/tmp/prebuilt-linux"
	prebuilt_inside=/var/tmp/prebuilt-linux
fi
# Its own few devices: the host's /dev has no business in a build.
mount -t tmpfs -o mode=0755 tmpfs "$root/dev"
for node in 'null 3' 'zero 5' 'full 7' 'random 8' 'urandom 9'; do
	# shellcheck disable=SC2086 # name and minor
	set -- $node
	# Rootless container user namespaces refuse mknod for device nodes;
	# bind the host's own /dev entry instead (the builder container is root).
	if ! mknod -m 666 "$root/dev/$1" c 1 "$2" 2>/dev/null; then
		: >"$root/dev/$1"
		mount --bind "/dev/$1" "$root/dev/$1"
	fi
done
ln -s /proc/self/fd "$root/dev/fd"
mkdir -m 1777 "$root/dev/shm"
mount -t tmpfs tmpfs "$root/run"
in_root() { chroot "$root" /usr/bin/env -i PATH=/usr/bin LANG=C "$@"; }
rm -f "$root/etc/resolv.conf"
cp -L /etc/resolv.conf "$root/etc/resolv.conf"
# pacman's own sandbox needs more than a chroot has.
grep -qx DisableSandbox "$root/etc/pacman.conf" || sed -i 's/^\[options\]/&\nDisableSandbox/' "$root/etc/pacman.conf"
sed -i 's/^#\?IgnorePkg *=.*/IgnorePkg = linux-aarch64 linux-firmware mkinitcpio/' "$root/etc/pacman.conf"
mapfile -t remove < <(in_root pacman -Qq | grep -E '^(linux-aarch64|linux-firmware.*|mkinitcpio.*)$' || true)
[ "${#remove[@]}" -eq 0 ] || in_root pacman -Rdd --noconfirm "${remove[@]}" >/dev/null 2>&1
[ -s "$root/etc/pacman.d/gnupg/pubring.gpg" ] || in_root pacman-key --init >/dev/null 2>&1
in_root pacman-key --populate archlinuxarm >/dev/null 2>&1
log=$out/pacman.log
pac() { in_root pacman --noconfirm --noprogressbar "$@" >>"$log" 2>&1 || { tail -20 "$log" >&2; echo "build-packages: pacman $1 failed" >&2; exit 1; }; }
pac -Syu --needed base-devel

for name in "${list[@]}"; do
	dir=$here/packages/$name
	build=$root/var/tmp/build/$name
	rm -rf "$build"
	mkdir -p "$build/src" "$build/out"
	cp -R "$dir"/. "$build/src/"
	case $name in
	gemini-base) cp "$here/image/initramfs/audio-start" "$here/image/initramfs/display-start" \
		"$here/image/tools/md1-fs-register.py" "$build/src/" ;;
	gemini-boot)
		"$here/image/release/build-image.sh" "$out"/repo/linux-gemini-[0-9]*.pkg.tar.xz "$cache/image" "$out" >"$out/image.log" 2>&1 ||
			{ tail -20 "$out/image.log" >&2; echo "build-packages: the boot image failed" >&2; exit 1; }
		cp "$cache/image/boot2/boot2-padded.img" "$build/src/boot2.img"
		;;
	esac
	# The recipes are this repository's own, which makepkg sources anyway. Ours need each other
	# only to run, apart from libplacebo, installed below.
	# shellcheck disable=SC1091,SC2154 # sourced at run time; arrays the PKGBUILD defines
	deps=$(cd "$dir" && . ./PKGBUILD && echo "${makedepends[*]:-}" && [ "$name" = gemini-base ] || echo "${depends[*]:-}")
	# shellcheck disable=SC2086 # the dependency list splits on purpose
	[ -z "${deps//[[:space:]]/}" ] || pac -S --needed --asdeps $deps
	if [ "$name" = mpv ]; then
		cp "$out"/repo/libplacebo-[0-9]*.pkg.tar.xz "$root/var/tmp/libplacebo.pkg.tar.xz"
		pac -U /var/tmp/libplacebo.pkg.tar.xz
	fi
	chown -R 65534:65534 "$build"
	echo "build-packages: $name"
	chroot_env=(PATH=/usr/bin HOME="/var/tmp/build/$name" LANG=C MAKEFLAGS="-j$(nproc)"
		PKGDEST="/var/tmp/build/$name/out" SRCPKGDEST="/var/tmp/build/$name/out")
	if [ -n "$prebuilt_inside" ]; then
		chroot_env+=(GEMINI_PREBUILT_KERNEL="$prebuilt_inside")
	fi
	if [ "$name" = linux-gemini ] && [ -n "$prebuilt_inside" ]; then
		makepkg_cmd='makepkg --nodeps --noprogressbar'
	else
		makepkg_cmd='makepkg --nodeps --noprogressbar && makepkg --allsource --nodeps --noprogressbar'
	fi
	chroot "$root" /usr/bin/runuser -u nobody -- /usr/bin/env -i "${chroot_env[@]}" \
		sh -c "cd /var/tmp/build/$name/src && $makepkg_cmd" \
		>"$out/$name.log" 2>&1 || { tail -30 "$out/$name.log" >&2; echo "build-packages: $name failed" >&2; exit 1; }
	for file in "$build"/out/*; do
		case $file in
		*.src.tar.*) to=$out/sources ;;
		*) to=$out/repo ;;
		esac
		# GitHub renames a file with an epoch's colon, so it goes; pacman reads the version inside.
		base=${file##*/}
		mv "$file" "$to/${base/[0-9]:/}"
	done
	rm -rf "$build"
done

mkdir -p "$root/var/tmp/repo"
mount --bind "$out/repo" "$root/var/tmp/repo"
rm -f "$out"/repo/gemini.* "$out"/repo/*.sig
in_root sh -c 'cd /var/tmp/repo && repo-add -q gemini.db.tar.gz *.pkg.tar.*' >>"$log" 2>&1 || { tail -5 "$log" >&2; exit 1; }
for kind in db files; do mv "$out/repo/gemini.$kind.tar.gz" "$out/repo/gemini.$kind.tmp"; rm -f "$out/repo/gemini.$kind"; mv "$out/repo/gemini.$kind.tmp" "$out/repo/gemini.$kind"; done
(cd "$out" && find repo sources -maxdepth 1 -type f -print0 | sort -z | xargs -0 sha256sum >SHA256SUMS)
cat "$out/SHA256SUMS"
