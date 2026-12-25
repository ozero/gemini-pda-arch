#!/bin/bash
# SPDX-License-Identifier: MIT
# Build target (aarch64) packages from this repository on an x86_64 host with
# rootless Docker. It builds a builder image with buildx, extracts the static
# qemu-aarch64 from multiarch/qemu-user-static, and runs build-packages.sh in a
# privileged builder container whose private binfmt_misc handles target chroots.
#
# usage: card/build-packages-container.sh CACHE_DIR OUTPUT_DIR [PACKAGE...]
#   PACKAGE   directories under packages/; all of them by default, as in build-packages.sh
#
# Environment:
#   PREBUILT_LINUX     managed cross-built kernel artifact (for example
#                      ~/artifacts/gemini-pda/linux-7.3.8-gemini-HASH) to package
#                      as linux-gemini without compiling it under QEMU
#   LOCAL_LINUX_REPO   local gemini-pda-linux checkout to expose to linux-gemini
#                      instead of fetching the commit from GitHub (default: ../gemini-pda-linux)
#   GEMINI_BUILD_IMAGE override the local builder image tag
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd -P)
usage() {
	sed -n '5,12p' "$0" >&2
	exit 2
}
[ "$#" -ge 2 ] || usage
command -v docker >/dev/null 2>&1 || { echo "build-packages-container: docker is required" >&2; exit 2; }

cache_dir=$1
out_dir=$2
shift 2
mkdir -p "$cache_dir" "$out_dir"
cache=$(cd "$cache_dir" && pwd -P)
out=$(cd "$out_dir" && pwd -P)

image=${GEMINI_BUILD_IMAGE:-gemini-pda-build-host:local}
docker buildx build --load -q -t "$image" \
	-f "$here/card/build-packages-container.Dockerfile" "$here/card" >/dev/null

qemu_dir=$cache/qemu
mkdir -p "$qemu_dir"
if [ ! -x "$qemu_dir/qemu-aarch64-static" ]; then
	cid=$(docker create multiarch/qemu-user-static:latest)
	trap 'docker rm -f "$cid" >/dev/null 2>&1 || true' EXIT
	docker cp "$cid:/usr/bin/qemu-aarch64-static" "$qemu_dir/qemu-aarch64-static"
	chmod 755 "$qemu_dir/qemu-aarch64-static"
	docker rm -f "$cid" >/dev/null
	trap - EXIT
fi

local_repo=${LOCAL_LINUX_REPO:-$here/../gemini-pda-linux}
if [ -d "$local_repo" ]; then
	local_repo=$(cd "$local_repo" && pwd -P)
fi

mounts=(
	-v "$here:/repo:ro"
	-v "$cache:/cache"
	-v "$out:/out"
	-v "$qemu_dir:/qemu:ro"
)
if [ -d "$local_repo/.git" ]; then
	mounts+=(-v "$local_repo:/local/gemini-pda-linux:ro")
fi
if [ -n "${PREBUILT_LINUX:-}" ]; then
	prebuilt=$(cd "$PREBUILT_LINUX" && pwd -P)
	[ -f "$prebuilt/Image.gz" ] && [ -d "$prebuilt/modules/lib/modules" ] || {
		echo "build-packages-container: invalid PREBUILT_LINUX: $prebuilt" >&2; exit 2; }
	mounts+=(-v "$prebuilt:/prebuilt-linux:ro")
fi

exec docker run --rm --privileged "${mounts[@]}" \
	--entrypoint /bin/bash "$image" \
	/repo/card/build-packages-container-inner.sh /cache /out "$@"
