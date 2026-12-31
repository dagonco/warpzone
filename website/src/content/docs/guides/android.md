---
title: "Android"
---

The `android` profile is for a phone or handheld with Android 11 or later. warpzone and Syncthing run in [Termux](https://termux.dev), without root. The folders, the sync, the pruning and the restart of Syncthing were checked on a Pixel 4 XL (Android 13, no card) and on an Android 16 emulator with a card. What was checked of each emulator app is in [Emulators](#emulators).

## What Android allows

- **Other apps' folders are closed.** "All files access" does not open `Android/data`, where many emulators keep their saves. Each emulator has to keep them in the shared storage or on the card, which you set once in its own settings. `provision device` skips a save folder it cannot read and says so.
- **warpzone edits no emulator or ES-DE setting.** Android hides which apps are open, so changing their files would not be safe.
- **There is no updater.** Update warpzone by running the installer again.
- **Android closes Termux when a game needs its memory.** `termux-api` lets Android start it again, usually after about 15 minutes and at most half an hour (16 minutes on the Pixel). If you will play on another console right away, open Termux and run `~/.termux/boot/warpzone &` first.

## Install

1. Install Termux from the Play Store and open it once. The GitHub build needs the Termux:Boot app (opened once, to start with the device) and the Termux:API app too; on the Pixel, Play Protect refused to install that build.
2. In Android's settings give Termux **All files access** (Special app access) and set its battery use to **Unrestricted**. Android closes Termux when that access changes: open it again.
3. In Termux, with a name of your choice for the device (`phone` here):

```bash
pkg upgrade && pkg install git
git clone https://github.com/dagonco/warpzone.git ~/.local/share/warpzone/src
sh ~/.local/share/warpzone/src/warpzone/data/termux.sh phone
```

The script installs Python, Syncthing and `termux-api`, starts Syncthing and prints the device's table for the config:

```toml
[devices.phone]
device_id = "XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX"
profile = "android"
folders = ["library", "saves", "frontend"]
storage = "/storage/XXXX-XXXX/Emulation"
self_update = false
```

`storage` is the folder `Emulation` on the card or, with no card, in the shared storage. Add `--storage DIR` to the command for another folder, or when there is more than one card. It can be one you already use: warpzone adds its folders to it and leaves the rest alone.

4. On the hub, add the table to the config, make the device's whitelist ([Whitelists](/warpzone/setup/whitelists/)) and run `provision hub`.
5. Copy the config to `~/.config/warpzone/config.toml` in Termux, with the hub's API key file it names, and run the last command of step 3 again. Now it installs the newest release and runs `provision device`.

From then on a script keeps Syncthing running and deletes hourly what leaves the whitelist. Its logs are in `~/.local/state/warpzone`. If Android keeps stopping Syncthing, turn on **Disable child process restrictions** in the developer options.

To update warpzone later, run that same command. Everything after `--` goes to [`updater.sh install`](/warpzone/reference/commands/#updatersh-install): `-- --channel rc` takes release candidates too.

## Emulators

`<storage>` is `/storage/emulated/0/Emulation`, or the `storage` of the device's table. The edition of each app matters: the ones from the Play Store often have no access to the shared storage.

| App | Edition | Settings |
|---|---|---|
| RetroArch | The [website](https://www.retroarch.com/?page=platforms)'s nightly (`com.retroarch.aarch64`). The Play Store one cannot see the library | Settings, Saving: turn off both "Sort ... into Folders by Core Name" (saves and save states) |
| ARMSX2 (PS2) | [GitHub](https://github.com/ARMSX2/ARMSX2/releases) (`com.armsx2`). The Play Store one only saves in `Android/data` | App data folder: Custom folder, `<storage>/DATA/ARMSX2` |
| Eden (Switch) | [The project's site](https://git.eden-emu.dev/eden-emu/eden/releases). Legacy for a Snapdragon 865 or older | Advanced settings, Custom paths: **both** Save Data Directory and NAND Directory, `<storage>/DATA/eden/nand` |
| PPSSPP (PSP) | The [website](https://www.ppsspp.org/download/)'s APK. The Play Store one was not tried | On the first start, Create or Choose a PSP folder; later, Settings, System, PSP storage settings, Memory Stick folder: `<storage>/DATA/PPSSPP` |
| melonDS (DS) | [GitHub](https://github.com/rafaelvcaetano/melonDS-android/releases) | Settings, Save Files: turn off "Save next to ROM file", then Save file directory: `<storage>/DATA/melonds/saves` |
| Azahar (3DS) | [GitHub](https://github.com/azahar-emu/azahar/releases), the vanilla APK. The Play Store one was not tried | On the first start, Select User Folder: `<storage>/DATA/azahar` |
| DuckStation (PS1) | [The project's Android beta](https://downloads.duckstation.org/android-testing/) | App Settings, Folders, Memory Cards: `<storage>/DATA/duckstation/saves`; answer Do Nothing to "Transfer Existing Files?". Leave the card type at one card for each game, by title |
| ES-DE | Any | ROMs directory `<storage>/library/roms`, game media directory `<storage>/ES-DE/downloaded_media` |

For each emulator, in this order, so that it opens the hub's saves instead of making its own:

1. Create its folder in `<storage>/DATA`.
2. Run `~/.local/share/warpzone/venv/bin/warpzone provision device phone` and wait until the saves are there.
3. Open the app and choose the folder.

The order matters most for ARMSX2: it makes `mcd001.ps2`, PCSX2 makes `Mcd001.ps2`, and Syncthing refuses to have both on Android. If that happened and the phone's cards are empty, delete them and the hub's arrive. ARMSX2 uses those without any change.

- **Switch users.** An Eden save belongs to a user, and all the users are in one file. When two devices already have users of their own, only one of the two files stays in use, and the saves of the other's users no longer show.
- **PS2 memory cards.** One card holds the saves of every game, and a conflict replaces the whole card: close the game and let it sync before playing on another console.

Dolphin has no row: its saves stay in `Android/data`, and the app has no setting to move them.

What was checked with real games on a Pixel 4 XL, with saves carried to a SteamOS console and back:

| System | Phone to console | Console to phone |
|---|---|---|
| PS2 (ARMSX2, PCSX2) | Yes | Yes |
| PS1 (DuckStation) | Yes | Yes |
| 3DS (Azahar) | Yes | Yes |
| DS (melonDS) | Yes | Yes |
| PSP (PPSSPP) | Yes, with PPSSPP 2.0.2 on both | Yes |
| Game Boy (RetroArch) | Yes, to the hub | Yes, from the hub |
| Switch (Eden) | No game runs on the Pixel, whose graphics driver crashes. Eden uses the hub's user and makes its saves where the other consoles have them | |

Keep each emulator at the same version on every console, and set the game's region alike: a save belongs to one edition of the game.

Copy the saves that are already on the device somewhere else before the first `provision device`: saves sync both ways, and when both sides have one the newer file wins.

## Notes on the apps

Seen on an AYN Odin 3 Portal with Android 15.

### ES-DE

- **Changing the ROMs directory.** ES-DE asks for it only in its first setup. To change it later, quit ES-DE, turn off its **All files access** in Android's settings and open it again: the setup runs once more. Keep the same application data directory, and do not let it create the system directories.
- **PS2 games** start with RetroArch unless told otherwise. Choose ARMSX2 in the main menu, Other settings, Alternative emulators. ES-DE keeps that choice in the system's gamelist, which syncs with the hub; a console without ARMSX2 falls back to its own default.
- **A PS2 game that closes with an error.** Android opens a game folder to an emulator only when you choose it in that emulator: in ARMSX2, add `<storage>/library/roms/ps2`, this exact folder.
- **Switch updates and DLC.** In Eden, add `<storage>/library/roms/switch` and `<storage>/library/extras/switch` as its folders of games, updates and DLC.
- **The theme downloader** fails on an AYN Odin 3 with `failed to lock file ... HEAD.lock` under the factory settings. Turn on **Force SELinux** in Android's settings, Odin Settings, Advanced; ES-DE documents this in its [Android guide](https://gitlab.com/es-de/emulationstation-de/-/blob/master/ANDROID.md), "Known problems on specific devices".

### RetroArch

- **Settings are written when it closes.** Use Quit RetroArch in its main menu, not Android's list of recent apps. Turn off the two sort options before the first game: with them on, RetroArch finds none of the hub's saves and puts its own where the other consoles do not look.
- **BIOS.** Settings, Directory, System/BIOS: a folder with your files, or `<storage>/library/bios`, which exists only when the device's whitelist has `!/bios`. If RetroArch does not show the card, give it **All files access**.
- **Sound and no picture.** With 1.22.2, a SNES game was black with the `gl` video driver; `vulkan` (Settings, Drivers, Video) shows it.
- **A black screen without sound when ES-DE starts a game.** RetroArch up to 1.22.2 runs a shell command while it is still loading and sometimes never comes back from it; it happened in most launches. The command is no longer in RetroArch's code, so take a nightly (2026-12-22 works) or a stable release newer than 1.22.2. It installs over the old one and keeps its settings. Starting the game from RetroArch's own menu also avoids it.
