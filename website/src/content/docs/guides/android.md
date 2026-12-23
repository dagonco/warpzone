---
title: "Android"
---

The `android` profile is for a phone or handheld with Android 11 or later. warpzone and Syncthing run in [Termux](https://termux.dev), without root. The folders, the sync, the pruning and the restart of Syncthing were checked on a Pixel 4 XL (Android 13, no card) and on an Android 16 emulator with a card. What was checked of each emulator app is in [Emulators](#emulators).

## What Android allows

- **Other apps' folders are closed.** "All files access" does not open `Android/data`, where many emulators keep their saves. Each emulator has to keep them in the shared storage or on the card, which you set once in its own settings. `provision device` skips a save folder it cannot read and says so.
- **warpzone edits no emulator or ES-DE setting.** Android hides which apps are open, so changing their files would not be safe.
- **There is no updater.** Update warpzone by hand.
- **Android closes Termux when a game needs its memory.** `termux-api` lets Android start it again, usually after about 15 minutes and at most half an hour (16 minutes on the Pixel). If you will play on another console right away, open Termux and run `~/.termux/boot/warpzone &` first.

## Install

1. Install Termux from the Play Store and open it once. The GitHub build needs the Termux:Boot app (opened once, to start with the device) and the Termux:API app too; on the Pixel, Play Protect refused to install that build.
2. In Android's settings give Termux **All files access** (Special app access) and set its battery use to **Unrestricted**. Android closes Termux when that access changes: open it again.
3. In Termux:

```bash
pkg upgrade && pkg install git python syncthing termux-api
git clone https://github.com/dagonco/warpzone.git ~/warpzone
python -m venv ~/warpzone-venv && ~/warpzone-venv/bin/pip install ~/warpzone
syncthing generate && syncthing device-id
```

4. On the hub, add the device to the config with that ID, make its whitelist ([Whitelists](/warpzone/setup/whitelists/)) and run `provision hub`:

```toml
[devices.phone]
device_id = "XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX"
profile = "android"
folders = ["library", "saves", "frontend"]
self_update = false
# With a card (its name is the folder in /storage):
# storage = "/storage/XXXX-XXXX/Emulation"
```

5. Copy the config to `~/.config/warpzone/config.toml` in Termux, with the hub's API key file it names. Then start Syncthing and provision:

```bash
(syncthing serve --no-browser >/dev/null 2>&1 &)
~/warpzone-venv/bin/warpzone provision device phone
```

From then on a script keeps Syncthing running and deletes hourly what leaves the whitelist. Its logs are in `~/.local/state/warpzone`.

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
2. Run `provision device` and wait until the saves are there.
3. Open the app and choose the folder.

The order matters most for ARMSX2: it makes `mcd001.ps2`, PCSX2 makes `Mcd001.ps2`, and Syncthing refuses to have both on Android. If that happened and the phone's cards are empty, delete them and the hub's arrive. ARMSX2 uses those without any change.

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
