#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Load backup copies of the MD1 md/ files into size-limited tmpfs and register them.

The three arguments are directories on ordinary storage that contain copies of
the md/ trees from the nvdata (Z), protect1 (X) and protect2 (Y) partitions.
This tool never opens, mounts or writes a block device or a real partition.

With --register --confirm-modem-start it mounts three separate size-limited
tmpfs filesystems, copies the contents of each md/ subtree into the root of
its drive (so md/NVRAM/... becomes Z:/NVRAM/..., matching the modem's view),
and publishes them through MT6797_MD1_FS_REGISTER_RAM_ROOTS on
/dev/mt6797-md1-fs-provider.
Registration triggers the cold modem owner: one attempt per boot, and a failed
start latches until a reboot. Without --register it only checks and hashes the
copies (dry run).
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import shutil
import stat
import struct
import subprocess
import sys
from pathlib import Path

DEV = "/dev/mt6797-md1-fs-provider"
O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

# struct mt6797_md1_fs_ram_roots { __u32 version; __s32 directory_fd[3];
#                                 __u32 flags; __u32 reserved; }
ROOTS = struct.Struct("=IiiiII")
VERSION = 1
PROVIDER_LIMIT_BYTES = 64 * 1024 * 1024
PROVIDER_LIMIT_INODES = 4096
MAX_FILE_BYTES = 16 * 1024 * 1024

# Each drive gets its own tmpfs superblock and a limit well inside the
# provider's 64 MiB / 4096 inode cap. nvdata's md/ is about 2.1 MiB of small
# files; protect1 and protect2 carry a few KB each.
LIMITS = {
    "Z": (32 * 1024 * 1024, 4096),
    "X": (8 * 1024 * 1024, 1024),
    "Y": (8 * 1024 * 1024, 1024),
}


def _iow(nr: int, size: int) -> int:
    return (1 << 30) | (size << 16) | (ord("M") << 8) | nr


IOCTL_REGISTER_RAM_ROOTS = _iow(0xF3, ROOTS.size)
IOCTL_CANCEL = (ord("M") << 8) | 0xF1


class LoaderError(RuntimeError):
    pass


def mountinfo() -> list[tuple[str, str]]:
    entries = []
    try:
        text = Path("/proc/self/mountinfo").read_text()
    except OSError:
        return entries
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 10 and fields[4] == "/":
            entries.append((fields[4], fields[9]))
        elif len(fields) >= 5:
            entries.append(("", fields[4]))
    return entries


def mount_targets() -> set[str]:
    targets = set()
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        if len(fields) >= 5:
            targets.add(fields[4].replace("\\040", " "))
    return targets


def path_contains_mount(path: Path) -> bool:
    target = os.path.realpath(path)
    for mount in mount_targets():
        if mount == target or mount.startswith(target.rstrip("/") + "/"):
            return True
    return False


def validate_source(label: str, source: Path) -> tuple[list[tuple[str, Path, int, str]], int, int]:
    if source.is_symlink() or not source.is_dir():
        raise LoaderError(f"{label}: source is not a real directory: {source}")
    resolved = Path(os.path.realpath(source))
    parts = resolved.parts
    if not parts or parts[0] == "/" and len(parts) <= 1:
        raise LoaderError(f"{label}: refusing filesystem root as a source")
    if any(part in {"dev", "proc", "sys"} for part in resolved.parts[:3]):
        raise LoaderError(f"{label}: source is under a kernel/device filesystem: {resolved}")
    md = resolved / "md"
    if md.is_symlink() or not md.is_dir():
        raise LoaderError(f"{label}: source has no real md/ directory: {md}")
    if path_contains_mount(md):
        raise LoaderError(f"{label}: source md/ contains or is a mount point: {md}")

    entries: list[tuple[str, Path, int, str]] = []
    total_bytes = 0
    total_inodes = 0
    # The modem sees the contents of md/ at each drive root (for example
    # Z:/NVRAM/NVD_IMEI/MP0B_001), not below an extra md/ directory.
    stack = [("", md)]
    while stack:
        rel_dir, directory = stack.pop()
        total_inodes += 1
        try:
            with os.scandir(directory) as iterator:
                children = sorted(iterator, key=lambda e: e.name)
        except OSError as error:
            raise LoaderError(f"{label}: cannot read {directory}: {error}") from error
        for child in children:
            if child.name in {".", ".."} or "/" in child.name:
                raise LoaderError(f"{label}: unsafe entry name: {child.name!r}")
            rel = f"{rel_dir}/{child.name}" if rel_dir else child.name
            try:
                info = child.stat(follow_symlinks=False)
            except OSError as error:
                raise LoaderError(f"{label}: cannot stat {rel}: {error}") from error
            if stat.S_ISLNK(info.st_mode):
                raise LoaderError(f"{label}: refusing symlink: {rel}")
            if stat.S_ISDIR(info.st_mode):
                if path_contains_mount(Path(child.path)):
                    raise LoaderError(f"{label}: refusing mount point inside md/: {rel}")
                total_inodes += 1
                stack.append((rel, Path(child.path)))
            elif stat.S_ISREG(info.st_mode):
                if info.st_size > MAX_FILE_BYTES:
                    raise LoaderError(f"{label}: file exceeds 16 MiB provider bound: {rel}")
                digest = hashlib.sha256()
                try:
                    fd = os.open(child.path, os.O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
                    with os.fdopen(fd, "rb") as stream:
                        while True:
                            block = stream.read(1024 * 1024)
                            if not block:
                                break
                            digest.update(block)
                except OSError as error:
                    raise LoaderError(f"{label}: cannot read {rel}: {error}") from error
                total_bytes += info.st_size
                total_inodes += 1
                entries.append((rel, Path(child.path), info.st_size, digest.hexdigest()))
            else:
                raise LoaderError(f"{label}: refusing special file: {rel}")
    max_bytes, max_inodes = LIMITS[label]
    if total_bytes > max_bytes - 2 * 1024 * 1024:
        raise LoaderError(
            f"{label}: md/ uses {total_bytes} bytes, too close to the {max_bytes} byte tmpfs limit"
        )
    if total_inodes + 128 > max_inodes:
        raise LoaderError(
            f"{label}: md/ uses {total_inodes} inodes, too close to the {max_inodes} inode limit"
        )
    if total_bytes == 0 or not entries:
        raise LoaderError(f"{label}: md/ has no regular files")
    return entries, total_bytes, total_inodes


def tree_digest(entries: list[tuple[str, Path, int, str]]) -> str:
    digest = hashlib.sha256()
    for rel, _path, size, file_digest in sorted(entries):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\0")
        digest.update(file_digest.encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def copy_tree(label: str, entries: list[tuple[str, Path, int, str]], target: Path) -> None:
    # Create directories first, then files, without following source symlinks.
    directories = sorted({"/".join(rel.split("/")[:i]) for rel, *_ in entries for i in range(1, len(rel.split("/")))})
    for rel_dir in directories:
        os.makedirs(target / rel_dir, mode=0o755, exist_ok=True)
    for rel, source, size, expected_digest in sorted(entries):
        destination = target / rel
        if destination.exists() or destination.is_symlink():
            raise LoaderError(f"{label}: refusing existing destination: {rel}")
        digest = hashlib.sha256()
        written = 0
        source_fd = os.open(source, os.O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
        try:
            dest_fd = os.open(
                destination,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_CLOEXEC,
                0o600,
            )
            try:
                with os.fdopen(source_fd, "rb", closefd=False) as src_stream, os.fdopen(
                    dest_fd, "wb", closefd=False
                ) as dst_stream:
                    while True:
                        block = src_stream.read(1024 * 1024)
                        if not block:
                            break
                        dst_stream.write(block)
                        digest.update(block)
                        written += len(block)
                    dst_stream.flush()
            finally:
                os.close(dest_fd)
        finally:
            os.close(source_fd)
        if written != size or digest.hexdigest() != expected_digest:
            raise LoaderError(f"{label}: copied content differs for {rel}")
    copied_digest = hashlib.sha256()
    for rel, _source, _size, _digest in sorted(entries):
        file_digest = hashlib.sha256((target / rel).read_bytes()).hexdigest()
        copied_digest.update(rel.encode("utf-8"))
        copied_digest.update(b"\0")
        copied_digest.update(str((target / rel).stat().st_size).encode("ascii"))
        copied_digest.update(b"\0")
        copied_digest.update(file_digest.encode("ascii"))
        copied_digest.update(b"\n")
    expected = tree_digest(entries)
    if copied_digest.hexdigest() != expected:
        raise LoaderError(f"{label}: copied tree digest mismatch")


def register(provider: str, root_dirs: list[Path]) -> None:
    fds = []
    try:
        for directory in root_dirs:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | O_CLOEXEC)
            fds.append(fd)
        dev_fd = os.open(provider, os.O_RDONLY | O_CLOEXEC)
        try:
            argument = ROOTS.pack(VERSION, fds[0], fds[1], fds[2], 0, 0)
            fcntl.ioctl(dev_fd, IOCTL_REGISTER_RAM_ROOTS, argument)
        finally:
            os.close(dev_fd)
    finally:
        for fd in fds:
            os.close(fd)


def cancel(provider: str) -> None:
    dev_fd = os.open(provider, os.O_RDONLY | O_CLOEXEC)
    try:
        fcntl.ioctl(dev_fd, IOCTL_CANCEL)
    finally:
        os.close(dev_fd)


def show_status(provider: str) -> int:
    print(f"provider={provider} present={'yes' if Path(provider).exists() else 'no'}")
    for path in (
        "/sys/kernel/debug/devices_deferred",
        "/sys/kernel/debug/mt6797-md1-fs-provider/state",
        "/sys/kernel/debug/mt6797_md1_fs_provider/state",
    ):
        try:
            text = Path(path).read_text(errors="replace")
        except OSError:
            continue
        lines = [line for line in text.splitlines() if any(word in line for word in ("modem", "md1", "ccci", "authority"))]
        print(f"{path}:")
        for line in lines or text.splitlines()[:20]:
            print(f"  {line}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Load backup copies of nvdata/protect1/protect2 md/ trees into size-limited tmpfs and register them.",
    )
    parser.add_argument("z_source", nargs="?", help="directory containing a copy of nvdata md/")
    parser.add_argument("x_source", nargs="?", help="directory containing a copy of protect1 md/")
    parser.add_argument("y_source", nargs="?", help="directory containing a copy of protect2 md/")
    parser.add_argument("--root", default="/run/md1-fs", help="base directory for the three tmpfs mounts")
    parser.add_argument("--provider", default=DEV, help="MD1 fs provider device")
    parser.add_argument("--register", action="store_true", help="mount, copy and register; default is dry run")
    parser.add_argument(
        "--confirm-modem-start",
        action="store_true",
        help="acknowledge that registration triggers the one-try-per-boot cold modem owner",
    )
    parser.add_argument("--cancel", action="store_true", help="cancel an unconsumed MD1 registration")
    parser.add_argument("--status", action="store_true", help="print provider/status only")
    args = parser.parse_args()

    if args.cancel:
        try:
            cancel(args.provider)
        except OSError as error:
            print(f"cancel failed: {error}", file=sys.stderr)
            return 1
        print("cancelled an unconsumed MD1 registration")
        return 0
    if args.status:
        return show_status(args.provider)
    if not (args.z_source and args.x_source and args.y_source):
        parser.error("Z, X and Y source directories are required (or use --status/--cancel)")
    if args.register and not args.confirm_modem_start:
        parser.error("--register requires --confirm-modem-start: registration can start the modem once per boot")
    if args.register and os.geteuid() != 0:
        print("error: --register mounts tmpfs and must run as root", file=sys.stderr)
        return 2

    sources = {"Z": Path(args.z_source), "X": Path(args.x_source), "Y": Path(args.y_source)}
    checked: dict[str, tuple[list[tuple[str, Path, int, str]], int, int]] = {}
    try:
        for label in ("Z", "X", "Y"):
            checked[label] = validate_source(label, sources[label])
            entries, total_bytes, total_inodes = checked[label]
            max_bytes, max_inodes = LIMITS[label]
            print(
                f"source={label} files={len(entries)} bytes={total_bytes} "
                f"manifest_sha256={tree_digest(entries)} "
                f"tmpfs_bytes_max={max_bytes} tmpfs_inodes_max={max_inodes}"
            )
    except LoaderError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if not args.register:
        print("dry_run=yes action=not-mounting-not-registering")
        return 0

    root = Path(args.root)
    targets = {label: root / label for label in ("Z", "X", "Y")}
    mounted: list[Path] = []
    try:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if Path(os.path.realpath(root)).parts[:2] in (("/", "dev"), ("/", "proc"), ("/", "sys")):
            raise LoaderError(f"refusing base directory under kernel/device filesystem: {root}")
        existing_mounts = mount_targets()
        for label in ("Z", "X", "Y"):
            target = targets[label]
            if str(target) in existing_mounts or os.path.ismount(target):
                raise LoaderError(f"{label}: target is already a mount point: {target}")
            if target.exists():
                if target.is_symlink() or not target.is_dir() or any(target.iterdir()):
                    raise LoaderError(f"{label}: refusing non-empty or unsafe target: {target}")
            else:
                target.mkdir(mode=0o700)
            max_bytes, max_inodes = LIMITS[label]
            options = f"size={max_bytes},nr_inodes={max_inodes},mode=0700"
            result = subprocess.run(
                ["mount", "-t", "tmpfs", "-o", options, "tmpfs", str(target)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                raise LoaderError(f"{label}: tmpfs mount failed: {result.stderr.strip()}")
            mounted.append(target)
            entries, _total_bytes, _total_inodes = checked[label]
            copy_tree(label, entries, target)
            print(
                f"root={label} path={target} type=tmpfs size_max={max_bytes} "
                f"inodes_max={max_inodes} files={len(entries)} copied=verified"
            )
        register(args.provider, [targets[label] for label in ("Z", "X", "Y")])
        print("registered=Z,X,Y provider=" + args.provider)
        print("modem_start=triggered-one-try-per-boot; watch UART/journal for cold owner and MD1 status")
        return 0
    except (LoaderError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        for target in reversed(mounted):
            subprocess.run(["umount", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
