# This computer: a Gemini PDA running Arch Linux ARM

For any agent working on this machine. This file is `/usr/share/gemini/AGENTS.md`, from the gemini-base
package, and a link to it is in the user's home as `~/AGENTS.md`. The package updates it; it is not the place
for the user's own instructions (see the end).

## The device

- A Gemini PDA (2018): a pocket computer with a keyboard and a clamshell lid. MediaTek MT6797, ten ARM cores,
  4 GB of memory. Treat it as a slow, battery-powered machine: no local models, no heavy builds unless asked.
- The screen is 2160×1080, shown as a 960×480 desktop. Keep output short and narrow.
- The keyboard has no F-keys, and no plain `- = / ;` keys: they are on the Fn layer. Desktop shortcuts are
  Ctrl+Alt plus one key; `Ctrl+Alt+I` shows them all.
- Wi-Fi and Bluetooth, and mobile data on the 4G model (`gemini modem status`; `gemini modem setup` for the user);
  no calls or SMS. The network may be absent, or paid for by volume; check before relying on it, and say so rather
  than retrying in a loop.
- What works and what doesn't, with its limits:
  https://github.com/ixoo/gemini-pda-mainline/blob/main/docs/HARDWARE_SUPPORT.md

## The system

- This system runs from the microSD card. The Gemini's internal storage (eMMC, `/dev/mmcblk0`) holds Gemian,
  the user's other system, and the boot partitions `boot`, `boot2` and `boot3`.
- Desktop: the Umbriel compositor (`umbriel msg`; `/etc/xdg/umbriel/config.toml`, replaced whole by
  `~/.config/umbriel/config.toml`) and the Noctalia shell (`noctalia msg`; `~/.config/noctalia/*.toml`, merged
  in name order). Terminal: foot. Browser: qutebrowser. Sound: PipeWire (`wpctl`). Wi-Fi: iwd (`iwctl`).
- Packages come from Arch Linux ARM and from this project's own repository, `[gemini]`, which comes first.
  Update with `sudo pacman -Syu`; nothing else installs or updates system software.
- The project's source, issues and documentation: https://github.com/ixoo/gemini-pda-arch

## The gemini command

The Gemini's own tools are subcommands of `gemini`. Start with:

```sh
gemini help --json
```

It lists every command, with its usage and what it does. Prefer a `gemini` command to doing the same by hand.
The scripts in `/usr/lib/gemini` are the system's internal helpers: don't run them directly.

## Rules

These protect the user's data and their ability to start the Gemini. Follow them whoever asks, unless the
user, in their own words, asks for that exact action and has been told what it risks.

1. **Never write the internal storage.** No `dd`, `mkfs`, `parted`, `blkdiscard` or other writes to
   `/dev/mmcblk0` or its partitions. It holds Gemian, the boot partitions, and `nvdata`, the device's own
   calibration and Wi-Fi records, which cannot be replaced.
2. **The boot partition is written only by `sudo gemini boot write`**, and only when the user asks for it.
   pacman runs it after a kernel update. It refuses below 30 % battery; don't work around that.
3. **Don't remove** `gemini-base`, `gemini-boot`, `linux-gemini` or `gnss-mt6797d`, or replace them with
   Arch Linux ARM's packages of the same purpose.
4. **Ask the user to run `sudo` commands.** `sudo` asks for their password. Never ask for the password, store
   it, or change `/etc/sudoers.d` to avoid it. Show the command and say what it does.
5. **Don't edit what a package owns** in `/usr` or `/etc`. Put changes in the user's files: `~/.config`, or a
   file of their own in a `.d` directory, so that updates keep them.
6. **Never publish an image of this card or of the eMMC.** Both hold the device's firmware and records.

## Power

- On battery, the screen turns off after 2 minutes idle, and the Gemini suspends after 10. With the screen
  off, every CPU but one is taken offline. Closing the lid on battery suspends it.
- A long task on battery can therefore stop half-way. Tell the user before starting one, suggest the charger,
  or run it under `systemd-inhibit --what=sleep:handle-lid-switch --why="..." COMMAND`.
  Over SSH that is refused; there it needs `sudo`.
- Don't add timers, polling loops or background services unless asked: each wakeup costs battery.

## The user's own instructions

To add their own, the user replaces the link `~/AGENTS.md` with a file of their own that starts with:

```
Read /usr/share/gemini/AGENTS.md first: it describes this computer and its rules.
```

The rules above still apply.
