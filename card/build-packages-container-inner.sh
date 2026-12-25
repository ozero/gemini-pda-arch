#!/bin/bash
# SPDX-License-Identifier: MIT
# Runs inside the privileged builder container from build-packages-container.sh.
# Registers qemu-aarch64 in this container's binfmt_misc, then runs the normal
# card/build-packages.sh with a fake aarch64 uname and a local linux source
# repository override when one is mounted.
set -euo pipefail

cache=$1
out=$2
shift 2

qemu=/qemu/qemu-aarch64-static
[ -x "$qemu" ] || { echo "missing $qemu" >&2; exit 1; }
install -Dm755 "$qemu" /usr/bin/qemu-aarch64-static

# Rootless Docker gives this container its own mount/user namespace; mount a
# private binfmt_misc instance so registering QEMU never touches the host.
mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc
# binfmt_misc takes the \xHH escapes as text; do not expand them with printf %b.
printf '%s\n' \
	':qemu-aarch64:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00:\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/usr/bin/qemu-aarch64-static:OCF' \
	>/proc/sys/fs/binfmt_misc/register

# The outer script is x86_64 bash; only the target chroot binaries run under
# QEMU. Report the target architecture to build-packages.sh and make sudo a
# pass-through, since this container is already root in its user namespace.
wrappers=/tmp/gemini-build-wrappers
mkdir -p "$wrappers"
cat >"$wrappers/uname" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "-m" ]; then
	echo aarch64
else
	exec /usr/bin/uname "$@"
fi
EOF
cat >"$wrappers/sudo" <<'EOF'
#!/bin/sh
exec "$@"
EOF
chmod 755 "$wrappers/uname" "$wrappers/sudo"
export PATH="$wrappers:$PATH"

if [ -d /local/gemini-pda-linux/.git ]; then
	export GEMINI_LOCAL_LINUX_REPO=/local/gemini-pda-linux
fi
if [ -d /prebuilt-linux ]; then
	export GEMINI_PREBUILT_KERNEL=/prebuilt-linux
fi

set +e
/repo/card/build-packages.sh "$cache" "$out" "$@"
rc=$?
chown -R 0:0 "$out" 2>/dev/null || true
exit "$rc"
