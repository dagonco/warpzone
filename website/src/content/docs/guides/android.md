---
title: "Android (AYN Odin 3 Portal)"
---

The `android` profile is for an Android handheld, with [ES-DE](https://es-de.org) as the frontend. Another frontend works too: leave `frontend` out of `folders`, and the hub's artwork and gamelists are not sent. warpzone and Syncthing run in [Termux](https://termux.dev), without root. The file access it needs was checked on an AYN Odin 3 Portal with Android 15, Termux from the Play Store (Python 3.13, Syncthing 2.1.1), Eden and ARMSX2 3.0.3.

## What it does differently

- **The card is named in the config.** Android mounts a card at `/storage/<card ID>`, so the device's table sets `storage`, a folder on it, and the profile puts everything below that ([Storage of a device](/warpzone/development/design/profiles/#storage-of-a-device)).
- **warpzone edits no emulator or ES-DE setting.** Android hides the processes of other apps, so warpzone cannot tell whether one is open and leaves its files alone. You set a few paths by hand, once.
- **A boot script replaces the timers.** Android has no systemd, so `provision device` writes `~/.termux/boot/warpzone`, which starts Syncthing with the console, starts it again if it stops, and [prunes](/warpzone/setup/whitelists/#automatic-pruning) every hour. Updating warpzone is done by hand.
- **No tools, songs or emulator settings layer.** A device that lists `tools`, `songs` or `settings` is refused with a clear message.

## Before you start

Copy the saves already on the console somewhere else before the first `provision device`. Save folders sync both ways: when the hub already has saves of the same game, the newer file wins.

## Install

1. Install Termux and open it once. The GitHub and F-Droid builds also need the Termux:Boot app, from the same place, to run scripts when the console starts; open it once too.
2. In Android's settings, give Termux **All files access** (Special app access) and set its battery use to **Unrestricted**.
3. In Termux, with a name of your choice for the console (`odin` here):

```bash
pkg upgrade && pkg install git
git clone https://github.com/dagonco/warpzone.git ~/.local/share/warpzone/src
sh ~/.local/share/warpzone/src/warpzone/data/termux.sh odin
```

The script installs Python and Syncthing, starts Syncthing and prints the console's table for the config:

```toml
[devices.odin]
device_id = "XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX"
profile = "android"
folders = ["library", "saves", "frontend"]
storage = "/storage/XXXX-XXXX/Emulation"
self_update = false
```

`storage` is the folder `Emulation` on the card. Add `--storage DIR` to the command for another one, or when the console has no card or more than one. It can be a folder you already use: warpzone adds `library/` and `ES-DE/` to it and leaves the rest alone.

4. On the hub, add the table to the config, make `patterns-odin.stignore` in `library/` ([Whitelists](/warpzone/setup/whitelists/)) and run `provision hub`.
5. Copy the config to `~/.config/warpzone/config.toml` in Termux, with the hub's API key file it names, and run the last command of step 3 again. Now it installs the newest release and runs `provision device`.

To update warpzone later, run that same command. Everything after `--` goes to [`updater.sh install`](/warpzone/reference/commands/#updatersh-install): `-- --channel rc` takes release candidates too.

Restart the console, unlock it and check with `pgrep syncthing` in Termux that it runs. If Android stops it in the background, turn on **Disable child process restrictions** in the developer options. The output of the last hourly prune is in `~/.local/state/warpzone/prune.log`. With `auto_prune = false` the script only looks after Syncthing.

## Paths to set by hand

| Where | Setting | Value |
|---|---|---|
| ES-DE | ROMs directory | `<storage>/library/roms`, which exists once the first game has arrived |
| ES-DE | Game media directory | `<storage>/ES-DE/downloaded_media` |
| ARMSX2 | Data folder | `<storage>/DATA/ARMSX2` |
| ARMSX2 | Game folder | `<storage>/library/roms/ps2`, this exact folder |
| Eden | Folders with games, updates and DLC | `<storage>/library/roms/switch`, `<storage>/library/extras/switch` |
| RetroArch | Settings, Saving: Sort Saves into Folders by Core Name, and the same for Save States | Off |
| RetroArch | Settings, Directory: System/BIOS | A folder with your BIOS files, or `<storage>/library/bios` |

ES-DE on Android asks for the ROMs directory only in its first setup. To change it later, quit ES-DE, turn off its **All files access** in Android's settings and open it again: the setup runs once more. Keep the same application data directory, and do not let it create the system directories.

Android gives an emulator access to a game folder only when you choose it in that emulator. If a PS2 game closes with an error when ES-DE starts it, add the game folder above in ARMSX2 itself.

RetroArch writes its settings when it closes: use Quit RetroArch in its main menu, not Android's list of recent apps. Change the two sort options before the first game. They are on by default on Android, and the other consoles keep all the saves in one folder, so with them on RetroArch finds none of the hub's saves and puts its own where the others do not look. `<storage>/library/bios` exists only when the console's whitelist has `!/bios` ([Whitelists](/warpzone/setup/whitelists/)). If RetroArch does not show the card, give it **All files access**.

On an AYN Odin 3 Portal with RetroArch 1.22.2, a SNES game had sound and no picture with the `gl` video driver; `vulkan` (Settings, Drivers, Video) shows it.

RetroArch up to 1.22.2 can hang on a black screen, without sound, when ES-DE starts a game: it runs a shell command while it is still loading, and sometimes never comes back from it. It happened in most launches on that console. RetroArch's code no longer has the command, so take a stable release newer than 1.22.2 or, until there is one, a [nightly build](https://buildbot.libretro.com/nightly/android/) (2026-12-22 works), which installs over the stable one and keeps its settings. Starting the game from RetroArch's own menu also avoids it.

ES-DE starts PS2 games with RetroArch unless told otherwise: with ARMSX2, choose it in ES-DE's main menu, Other settings, Alternative emulators. ES-DE keeps that choice in the system's gamelist, which syncs with the hub, so another console with ES-DE that has no ARMSX2 falls back to its own default.

On an AYN Odin 3, ES-DE's theme downloader fails with `failed to lock file ... HEAD.lock` under the factory settings. Turn on **Force SELinux** in Android's settings, Odin Settings, Advanced; ES-DE documents this in its [Android guide](https://gitlab.com/es-de/emulationstation-de/-/blob/master/ANDROID.md), "Known problems on specific devices".

The media folder holds the artwork of the whole hub, not only of the games in the whitelist, which is why it is on the card.

## Saves

| Emulator | What syncs | Same hub folder as |
|---|---|---|
| Eden | Saves and user profiles | Eden on the Steam Deck |
| ARMSX2 | Memory cards | PCSX2 on the Steam Deck |
| RetroArch | Saves and save states | RetroArch on every console (Knulli shares only the saves) |

- **Switch user profiles.** A save belongs to a user profile, and all the profiles are in one file, so a second console must take the profiles of the first one. Set up one console, let it sync, and on the next one run `provision device` before you create users or play. When both already have users, copy both folders aside first: only one profile file stays in use, and the saves of the other's users no longer show.
- **PS2 memory cards.** One card holds the saves of every game, and a conflict replaces the whole card. Close the game and let it sync before playing on another console. PCSX2 names its cards `Mcd001.ps2` and ARMSX2 `mcd001.ps2`: select the same file name, capitals included, in both.
- **Uninstalling Eden** deletes its folder in `Android/data`. Syncthing then stops that folder with an error and sends no deletion to the hub.

The save states of Eden and ARMSX2 are not synced. A RetroArch save state may not load on a console with another version of the core; a save made in the game does.

## A new card

The path of the card changes with the card. See [Storage of a device](/warpzone/development/design/profiles/#storage-of-a-device).
