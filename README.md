# gemini-pda-arch

> **This is unfinished software. You use it at your own risk.** It has been tested on one Gemini. It
> can lose your data, stop working or damage your device, and it comes with no warranty and no promise
> of support. Back up your Gemini first. Don't rely on it for calls, alarms or anything important.

This repository builds the Arch Linux ARM system for the Gemini PDA, a 2018 pocket computer with a
keyboard and a MediaTek MT6797 chip. It runs on a mainline Linux kernel, with the Umbriel compositor
and the Noctalia desktop. [pdalinux.com](https://pdalinux.com) shows it.

[What works and what doesn't](https://github.com/ixoo/gemini-pda-mainline/blob/main/docs/HARDWARE_SUPPORT.md),
the device facts and the safety rules are in [gemini-pda-mainline](https://github.com/ixoo/gemini-pda-mainline).
The kernel is in [gemini-pda-linux](https://github.com/ixoo/gemini-pda-linux).

## Install it

You need:

- a Gemini PDA that starts Gemian, its Debian system, with Wi-Fi working;
- a microSD card of 8 GB or more, which is **erased**;
- the charger, and about half an hour.

Everything happens on the Gemini; no computer is needed. The installer makes the card from Arch Linux
ARM's own files, takes the Wi-Fi and other firmware from your own Gemian, and writes one partition of
the Gemini's storage, after saving what it holds: `boot2` or `boot3`, as you choose. Gemian itself stays
as it is.

**Which boot partition?** The Gemini has three, and the keys you hold when you switch it on choose one:

| Partition | Keys | The new system can go there |
| --- | --- | --- |
| `boot` | Esc alone | No, not yet |
| `boot2` | Hold the side key, press Esc until the Gemini vibrates, keep holding the side key | Yes |
| `boot3` | Hold the side key and Esc together | Yes |

A start from `boot3` has not been tried on a real Gemini yet; `boot2` has. The installer shows what each one
holds now. Choose the one whose system you don't need: it is replaced, and
`restore` puts it back. The installer never replaces the only copy of the Gemian that you run it from.


1. Read the [safety rules](https://github.com/ixoo/gemini-pda-mainline/blob/main/docs/SAFETY.md) and
   back up your Gemini.
2. In Gemian, open a terminal and get the installer from the
   [latest release](https://github.com/ixoo/gemini-pda-arch/releases):

   ```
   curl -fLO https://github.com/ixoo/gemini-pda-arch/releases/latest/download/gemini-installer.tar.gz
   tar xf gemini-installer.tar.gz
   cd gemini-installer
   sudo ./gemini-install
   ```

3. Read what it says, and answer its questions: whether to go on, which boot partition, and whether to erase
   the card. It downloads about 1.5 GB. At the end it says which keys start the new system, and which Gemian.
4. Unplug the charger: with it, the Gemini starts again by itself, in a charging mode that cannot start
   the new system. Power the Gemini off, then start it with the keys of your choice:
   - **`boot2`:** hold the silver side key, then press Esc as well until the Gemini vibrates. Let go of Esc, and
     keep the side key held until the screen shows something.
   - **`boot3`:** hold the silver side key and Esc together until the screen shows something.

   Then connect the charger again. Use the same keys each time you want this system.
5. The first start installs the packages, which takes a few minutes, then asks for your keyboard, your city, a
   user name and a password. Join your Wi-Fi from the bar once the desktop is up.

If the power goes during the first start, start again the same way: it repeats the step. If it stops with an
error twice, start Gemian and run the installer again.

**To start Gemian**, use the keys that the installer named: without the side key, on most Geminis.

**To undo it**, start Gemian and run `sudo ./gemini-install restore` in the same folder. It puts back
what the boot partition held.

**To update**, run `sudo pacman -Syu`. When that brings a new kernel, it also writes the new boot image, and a
note on the desktop asks you to start again. Keep the Gemini on until `pacman` is done. Where it can't write
it, for instance with the battery below 30 %, the note says why; run `sudo gemini boot write` later.

It writes the partition that this system runs from. To use the other one, name it: `sudo gemini boot write boot3`.
It saves what that one holds first, and never replaces the Gemian that the installer found.

**If a new kernel doesn't start**, go back to the one before it. It is on the card, as
`/var/lib/gemini/boot-previous.img`. Start Gemian and run there, with `boot3` if you chose that one:

```sh
sudo mkdir -p /mnt/arch
sudo mount /dev/mmcblk1p1 /mnt/arch
cd /mnt/arch/var/lib/gemini
sudo sh /mnt/arch/usr/lib/gemini/flash-boot boot-previous.img "$(sha256sum boot-previous.img | cut -d' ' -f1)" boot2
```

If the card has no `usr/lib/gemini/flash-boot`, it is older than that name: use `/mnt/arch/usr/bin/flash-boot2` instead.

**To build a kernel module**, install `linux-gemini-headers` and `base-devel`. Then, in the module's directory:

```sh
make -C /usr/lib/modules/$(uname -r)/build M=$PWD modules
sudo make -C /usr/lib/modules/$(uname -r)/build M=$PWD modules_install
```

It stays in `/usr/local/lib/modules` on the card, for this one kernel: after a kernel update, build it again.
Nothing loads it by itself; use `modprobe`, or name it in a file in `/etc/modules-load.d`.

### Gemini 4G (X25) modem

The release image includes the MT6797 modem driver. On a Gemini 4G (X25), the first start's boot reads
this unit's own stock `nvdata`, `protect1` and `protect2` partitions read-only, registers the
calibration in RAM and starts the modem once; nothing needs to be copied from Gemian or uploaded. Wi-Fi-only
Geminis run the same image with the modem left off.

**Mobile data** has an icon in the bar: the signal, or crossed out when it is off. Tap it to switch mobile data
on or off, or to change its connection; `gemini modem setup` opens the same page in any terminal.

Each time it goes on, the SIM is read again. A SIM that worked before gets its own settings back, and a SIM
with only one possible connection is connected at once. For the others, choose your plan from the list, or enter
the APN by hand. Nothing is ever tried with the settings of another SIM. After putting in another SIM, switch
mobile data off and on; no restart is needed. Off switches the radio off as well, and stays off after a restart.

From a terminal or a script:

```
sudo gemini modem connect
printf '%s\n' PASSWORD | sudo gemini modem connect --apn APN --auth 3 --user USER --password-stdin
sudo gemini modem disconnect
```

`sudo gemini modem status` shows the saved settings (without logins), the modem's state, and the `wwan0` address,
route and DNS. The settings are in `/etc/gemini/modem.json` (root only).

The network mode (the modem's `AT+ERAT`) is `3,4` unless you set another one, which then holds for every SIM and
every connection:

```
sudo gemini modem connect --erat 3,4
```

It connects again with that value and, if that works, keeps it in `/etc/gemini/modem-options.json`. You can also
write that file yourself, as `{"erat": "3,4"}`, and switch mobile data off and on. Delete it to go back to the
default. If the file has a mistake, the default is used, and `gemini modem status` says so.

Wi-Fi is preferred while both are on.
The list of connections comes from LineageOS and Android (Apache-2.0) and is updated by hand with
`card/update-carriers.py`; only Rakuten Mobile and IIJmio were tried on a Gemini. Voice, SMS, eSIM, CDMA and SIM
PIN are not supported, and deep modem suspend is not productized: while the modem is active, suspend uses s2idle.
Fresh-install validation on a Gemini 4G is still in progress.

**The Gemini's own commands** are under one name, `gemini`. `gemini help` lists them, and `gemini help --json`
gives the same list as data, for scripts and agents. They were renamed once; [MIGRATING.md](MIGRATING.md) has the
old names.

**For AI agents** on the Gemini, `~/AGENTS.md` describes the device, the `gemini` command and the rules that
keep the Gemini's own storage safe. It is a link to [the packaged file](packages/gemini-base/AGENTS.md), which
follows updates; to add your own instructions, replace the link with your own file, as its last section says.

The card has no known password and no SSH server running. To start one, now and at every start, run
`sudo systemctl enable --now sshd`.

### Signatures

The installer and this project's package list, which holds the SHA-256 of every package, are signed twice,
and both signatures have to be right:

| Key | Checked by | Fingerprint |
| --- | --- | --- |
| [Ed25519](packages/gemini-base/gemini.gpg) | `gpg` and `pacman`, which also want it on each package | `6E15 F2F8 8A6F 92C3 DA4F  FFD4 044B 6640 31D7 E6C8` |
| [ML-DSA-87](packages/gemini-base/gemini-mldsa.pub), a post-quantum signature (FIPS 204) | OpenSSL 3.5 or later, through [verify-list](packages/gemini-base/verify-list) | SHA-256 of the key in DER form: `c21e23a9 5d2ea8ba de1d6607 e33f5707 bf23f6d9 ab38c120 9902fd5b 1e71f43a` |

There are two because `pacman` uses GnuPG, whose version in Arch has no post-quantum signatures. The
installer checks both before it uses a package, and stops if one is missing or wrong. The installed system has
both keys: `pacman` checks the first at every update, and a pacman hook the second, before anything is installed.

This covers what this project makes. Most of the system comes from Arch Linux ARM, and its packages, like the
few tools taken from Alpine Linux, have conventional signatures only.

To check the installer itself before you run it, get its signature and the key, and compare the fingerprint
that `gpg` shows with the one above. `gpg` also warns that it doesn't know whose key it is.

```
curl -fLO https://github.com/ixoo/gemini-pda-arch/releases/latest/download/gemini-installer.tar.gz.sig
curl -fLO https://raw.githubusercontent.com/ixoo/gemini-pda-arch/main/packages/gemini-base/gemini.gpg
gpg --import gemini.gpg
gpg --verify gemini-installer.tar.gz.sig
```

The post-quantum one needs a newer OpenSSL than Gemian's, so check it on a computer, with
`gemini-installer.tar.gz.mldsa` from the same release and `gemini-mldsa.pub` from this repository:

```
openssl pkeyutl -verify -pubin -inkey gemini-mldsa.pub -rawin \
    -in gemini-installer.tar.gz -sigfile gemini-installer.tar.gz.mldsa
```

## What is here

| Path | What it does |
| --- | --- |
| [install/](install) | What runs on the Gemini: the installer, the first start's package step, and the copy of the firmware from Gemian |
| [packages/](packages) | Arch recipes: `gemini-base` (setup, power, desktop defaults), `linux-gemini` (the kernel, and its headers), `gemini-boot` (the boot image, which holds that kernel, and its writer), the GNSS daemon, the VA-API video driver, a Japanese font, and patched Umbriel, Noctalia, libcamera, libplacebo and mpv |
| [card/](card) | Builds, signs and publishes the packages and the pacman repository; also a script that takes the firmware from Planet Computers' own download |
| [image/](image) | Builds the boot image: a kernel, a device tree and a small system in memory that starts the card |
| [image/release/](image/release) | The public version of that small system, from Alpine Linux packages |

## Make a release

GitHub builds, signs and publishes it, with [release.yml](.github/workflows/release.yml):

1. Raise `pkgver` or `pkgrel` of each package that changed. Only those are built; the others stay as they are
   published. For another kernel, put the commit of
   [gemini-pda-linux](https://github.com/ixoo/gemini-pda-linux) in `linux-gemini`'s recipe, and raise both its
   version and `gemini-boot`'s.
2. Write [RELEASE_NOTES.md](RELEASE_NOTES.md), commit, and push a tag such as `v2.0.1`.
3. When the build is done, GitHub asks the maintainer. Once approved, the last job signs everything and
   publishes it: the packages first, then the release with the installer.

To try a build first, run the workflow by hand, on the Actions page. It publishes nothing, and leaves the packages in
the run's `out` file, to install on a Gemini with `sudo pacman -U FILE`. **Do that before you approve a release:** an
approved one reaches every Gemini with its next update.

Test those packages in the emulated Gemini of [gemini-pda-qemu](https://github.com/ixoo/gemini-pda-qemu) too, before
the tag. [emulator-test.sh](card/emulator-test.sh) makes a new card from them as the installer does, and it has to get
through its first start to the desktop. It runs on any Linux host with pacman, as root, and takes some 40 minutes:

```
sudo card/emulator-test.sh out/repo ../gemini-pda-qemu /tmp/emulator
```

The card has no firmware, and the emulator has no radios, sound or sleep. The workflow runs the same test when
asked, with `emulate` ticked; it is off by default, as it takes long.

The signing keys are two secrets of the `release` environment, `ED25519_KEY` and `MLDSA_KEY`, which no job gets
before the approval. The build never has them.

## Keep up with Arch

Our repository comes first in `pacman.conf`, so our patched package stays installed even when Arch has a newer
one. Every Monday [arch-check.yml](.github/workflows/arch-check.yml) compares the published packages with Arch
Linux ARM's, and opens an issue when one is behind or needs a library that Arch no longer has. Then:

1. Take Arch's new recipe, put our patches on it, and set `pkgrel` to Arch's with `.1` after it.
2. Run the release workflow by hand, and try what it built.
3. [Release it](#make-a-release).

## Build it yourself

On an arm64 Linux host, `sudo card/build-packages.sh CACHE OUTPUT` builds every package, in an Arch Linux ARM
root of its own. On an x86_64 host with rootless Docker and buildx, `card/build-packages-container.sh CACHE
OUTPUT [PACKAGE...]` builds the same target packages in a privileged builder container: it builds the
host-tools image with buildx, extracts static `qemu-aarch64` from `multiarch/qemu-user-static`, and
registers it in the container's own binfmt_misc so the target chroot runs under QEMU user emulation. Pass
`LOCAL_LINUX_REPO=/path/to/gemini-pda-linux` (default: the sibling checkout) to build `linux-gemini` from
a local commit that is not on GitHub yet. Emulation is slow for the kernel compile, so prefer the managed
x86_64 cross build (`gemini-pda-linux/scripts/kernel build`) and pass its artifact directory as
`PREBUILT_LINUX=~/artifacts/gemini-pda/linux-7.3.8-gemini-HASH`: `linux-gemini` is then packaged from
those native aarch64 outputs without compiling the kernel under QEMU (the prebuilt mode produces
`linux-gemini` only; `linux-gemini-headers` comes from a normal build).

1. `sudo card/build-packages.sh CACHE OUTPUT` builds every package, in an Arch Linux ARM root of its own.
   `gemini-boot` gets its boot image from `linux-gemini`, through `image/release/build-image.sh`.
   `OUTPUT/repo` is the pacman repository and `OUTPUT/sources` holds the sources of what is in it.
2. `cat KEY.asc KEY.pem | card/sign-release.sh OUTPUT` packs the installer and signs it, the packages and
   their list, with your own Ed25519 and ML-DSA keys. First replace `gemini.gpg`, `gemini-trusted` and
   `gemini-mldsa.pub` in `packages/gemini-base`, before step 1.

Each package also builds by itself with `makepkg` in its directory, except `gemini-boot` and `gemini-base`, for
which `build-packages.sh` adds files.

To try a build before it is published, serve `OUTPUT/repo` over HTTP and give its address to the
installer: `sudo GEMINI_REPO=http://... ./gemini-install`.

Without `--public`, `compose-station.py` makes the author's own image, from a private base that holds keys
and firmware.

No firmware, keys or calibration data are in this repository or in the packages. Never publish a card that
was installed: it holds your device's firmware.

## History

The files and their history come from gemini-pda-mainline, where they were under `experiments/` until
December 2026. Commits kept only these files, so they have new hashes. A comment or commit message that
names a path under `experiments/` means [gemini-pda-experiments](https://github.com/ixoo/gemini-pda-experiments);
`configs/` or a patch number means [gemini-pda-linux](https://github.com/ixoo/gemini-pda-linux); `docs/`, or a
commit that is not here, means gemini-pda-mainline. "The owner" is the project's author, and "the station" is their Gemini.

## Checks

`./check` looks for personal paths, keys, MAC addresses, images and firmware, and runs ShellCheck. Run
it before you commit.

## Contributing

There is no agreement to sign. Your contribution has the license of the file it changes, and
[MIT](LICENSE) for a new file that states none. Sign off every commit with `git commit -s`: it
certifies that you may submit the work under that license
([Developer Certificate of Origin](https://developercertificate.org/)).

## License

[MIT](LICENSE), with two exceptions:

- a file that states another license has that one;
- a patch has the license of the code it changes.

A package recipe's license is separate from that of the program it builds.

No firmware is included. This project is not affiliated with Planet Computers, MediaTek, Google or
Arch Linux ARM.
