# SPDX-License-Identifier: MIT
# Host-side tools for card/build-packages-container.sh. The aarch64 target
# packages are built inside an Arch Linux ARM root under QEMU user emulation
# registered in the container's own user namespace.
FROM archlinux:latest
RUN pacman -Syu --noconfirm --needed \
        bash coreutils curl gnupg libarchive util-linux python dtc cpio xz \
        sudo gawk sed grep tar gzip findutils diffutils git
