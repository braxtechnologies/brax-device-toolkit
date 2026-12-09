# Brax Device Toolkit

A desktop app (Windows and Linux) for maintaining a supported BraX3 phone. It
detects the phone, shows which operating system it runs, and backs up, restores,
writes and verifies the phone's identity records.

**This is the 0.1.0-beta (M1) preview.** The window is a new interface. A device image
backup can be written back to its phone (the system, not the identity).

## What 0.1.0-beta M1 can do

| Area | Status in this build |
| --- | --- |
| Supported phone | BraX3 only. Any other phone is shown as unsupported. |
| OS detection | iodéOS and Ubuntu Touch are detected. Any other OS gets an Unsupported state with its reason. |
| Identity backup, restore, write and verify (IMEI) on Ubuntu Touch | Available on Linux only. On Windows the app refuses it in this beta, because entering service mode there is not tested yet. When developer mode (ADB) is on, an Ubuntu Touch phone restarts by itself to enter service mode once its screen is unlocked (you may also hold Power); otherwise the app asks for a manual restart. Restart & verify and the check after a restore still ask for a manual restart, because the phone has just left service mode and is not back on ADB yet. |
| Identity backup on iodéOS (over ADB) | Read-only; the phone does not restart. Reads the serial, IMEI SIM 1/2 and Bluetooth MAC through USB debugging on iodéOS 7.10 builds the app recognises. |
| Identity restore and write on iodéOS | Not available: iodéOS has no service (META) mode. |
| Factory partitions backup | Read-only dump of proinfo, nvcfg, nvdata, nvram, protect1, protect2 and persist (about 241 MB / 230 MiB, about 1-2 minutes) through the vendor SP Flash Tool v6. Also decodes the factory Wi-Fi and Bluetooth MAC from nvdata. On Ubuntu Touch only that phone may be connected, and it restarts into download mode by itself when developer mode (ADB) is on and its screen is unlocked (holding Power works too; otherwise the app asks for a manual restart); on iodéOS the dump is matched to the phone by its Bluetooth MAC. Verified on Linux with iodéOS 7.10; Windows is untested; the Ubuntu Touch dump is pending a hardware test. |
| Device image backup | Read-only dump of every partition except user data (64 partitions, about 10.6 GiB, about 10-20 minutes) through SP Flash Tool v6, saved in `<data folder>/images/<record>/` with a manifest and a SHA-256 per partition. It runs the same way as the factory partitions backup and has the same rules for restarting and for which phone may be connected. The preloader, the partition table and the reserved otp/flashinfo regions are not read; every OS package carries the first two. Restoring an image is not in this build. Not yet run on a phone. |
| My data backup | Read-only copy of your files over ADB into `<data folder>/mydata/<record>/`, plus a list of installed apps. iodéOS: shared storage (`/sdcard`) without its `Android` folder. Ubuntu Touch: Documents, Downloads, Music, Pictures and Videos, when Developer mode is on. Every file the phone lists must arrive with the same size, otherwise nothing is saved as a verified backup; a SHA-256 of each copy is saved. App data, accounts, messages and settings are not copied. Tried on Linux with Ubuntu Touch; iodéOS and Windows are untested. |
| Restore: go back to a backup | Every backup records the OS it was made on, and the history shows it, so one phone can have backups made on Ubuntu Touch and on iodéOS. Backup & Restore → Restore groups the selected phone's verified backups by that OS. Going back to one is guided: (1) install that OS with Install OS (the latest official package; another OS means a firmware upgrade that erases the phone), (2) Restore my files copies the My data backup of that OS back over ADB into the same folders. Files already on the phone are never overwritten or deleted; a file that differs is left as it is and reported; every backup file is checked against its SHA-256 before anything is copied. Files are restored only onto the OS they were backed up on. IMEIs and calibration are not part of it. Writing a device image backup back is not in this build. The file restore was run on a real phone with iodéOS on Linux (deleted files came back with the same SHA-256, a file changed on the phone was left alone and reported, a second run copied nothing) and with Ubuntu Touch (after iodéOS → Ubuntu Touch, the Ubuntu Touch backup's files came back with the same SHA-256); on Windows it is untested. |
| Support bundle (Logs & Support → Device logs) | Read-only collection of the phone's logs over ADB into one zip in `<data folder>/support/`. iodéOS: device info, logcat, the crash log and optionally a full bugreport. Ubuntu Touch (Developer mode on): device info, the system journal and the journal of the previous start. The toolkit's own session is always included. You review the items, with the personal data each holds, and can leave any out before saving. By default the serial number and IMEIs are masked except their last 4 characters; MAC addresses, app names and network names are not masked. Nothing is uploaded. The live kernel log is refused by both OS builds over ADB (on iodéOS it is inside the bugreport). Without a phone that answers over ADB, only what the toolkit detected and its session are collected. Tried on Linux with iodéOS and Ubuntu Touch; Windows is untested. |
| Setup | A checklist of what the PC needs for a BraX3, with a Fix per row. Linux: ADB & fastboot, SP Flash Tool v6, udev rules for USB vendor `0e8d` (they also keep ModemManager off the phone), dialout group (optional), and adb and fastboot in the terminal (optional: Fix adds the installed platform-tools folder to `PATH` in a marked block of `~/.bashrc`; open a new terminal afterwards; the app itself needs no `PATH`). Windows: MediaTek USB driver, ADB & fastboot, SP Flash Tool v6. ADB & fastboot come from Google (`dl.google.com`, platform-tools 37.0.3); SP Flash Tool and the driver from the Brax downloads page (`download.os-source.co/brax3/flash-tool/`). Every download has its size and SHA-256 built into the app, and files from Brax must also carry a valid minisign signature of the Brax key; a download that fails a check is deleted. Tools go to `<data folder>/tools/<tool>/<version>/` and never replace system packages. Administrator rights are asked per action: pkexec for the udev rules and dialout, UAC for the driver. Tried on Linux (downloads, checks and installs); the administrator fixes and all of Windows are untested. Rockchip tools are not listed: the app supports only the BraX3 and they are not on the downloads page yet. |
| Install OS | Installs an iodéOS or Ubuntu Touch SP Flash package (`…-brax3-spflash.zip`) with the vendor SP Flash Tool v6. Packages come from the Brax downloads page (`download.os-source.co/brax3/`) or from a file you already have; a package must match its published SHA-256, and a Brax minisign signature next to it is verified (a wrong one is refused; without one the package is marked "Checksum matched"). The app writes exactly the partitions the package's scatter file marks for download (25 in the current packages, the preloader included; slot A only), then restarts the phone. Never in the list of written partitions: the factory partitions (proinfo, nvcfg, nvdata, nvram, protect1, protect2, persist), the security configuration and the partition table; a package that lists one of them is refused. Before an install the app requires: a verified factory partitions backup of this phone on this PC, only this phone connected, the phone started normally on slot A, and at least 20 % battery. The same OS is installed with the tool's "Download only" (the listed partitions are written in place) and your data is kept by default. Another OS (iodéOS ↔ Ubuntu Touch) is installed with the tool's "Firmware upgrade", because the two use different partition tables: the table is rewritten, your data is always erased, and SP Flash Tool keeps the factory partitions; a package whose partition list does not mark every factory partition as kept is refused for this. The downloads list offers only the latest version of each OS. Installing a version older than the one the phone runs is blocked in this build, from the list and from a file (the version is read on iodéOS only). A package file you choose yourself (Custom ROM) is always installed with a firmware upgrade and erases your data; a file whose partition list does not mark every factory partition as kept is refused (the iodéOS 7.9 package is: it does not mark nvdata). You confirm by typing `INSTALL`; once writing has started it cannot be cancelled. A record is saved in `<data folder>/installs/<record>/`. Tried on Linux on two phones: Ubuntu Touch 0.9.8-beta with data erased (written in about 4 minutes) and iodéOS 7.10 over iodéOS 7.10 with data kept (about 2 minutes; the phone started and its data was still there). The firmware upgrade was run in both directions on one phone, on Linux: Ubuntu Touch → iodéOS 7.10 (the phone started iodéOS and its IMEIs matched the identity backup made before) and iodéOS 7.10 → Ubuntu Touch 0.9.8-beta (all 25 partitions written, the phone started Ubuntu Touch and its modem reported the same two IMEIs). An older version written with download only (iodéOS 7.10 → 7.9, tried once before the custom ROM rule) left the phone on its recovery screen with an error, which is why a package file is no longer installed that way. Not tested: Windows, a phone that has to be restarted by hand, a custom ROM install of another build than the official one (the official iodéOS 7.10 file was installed that way over 7.9: the phone started 7.10 and its IMEIs matched the identity backup made before). If an install stops, the recovery lock clears itself once that phone is seen started normally. After an install that erases data the app cannot see the phone until USB debugging or Developer mode is on again, so check the first start on the phone. |
| Restore a device image | Backup & Restore → Restore → "Restore the device image". No OS package and no download: every system partition comes from your device image, and the partition table of its OS and the first-stage loader are built into the app. Works from any OS on the phone, and with Rescue for a phone that does not start. It erases the phone, works only on the phone the backup was made on, and never writes the IMEIs or calibration. Apps and settings do not come back; your files do, with the My data restore. Tested from Ubuntu Touch back to an iodéOS 7.10 image. |
| Full backup (Ubuntu Touch) | Backup & Restore → Full backup. Everything the phone keeps in its data partition (apps, app data, settings and files) as one archive in `<data folder>/fulldata/`, copied over ADB while the phone runs; only what is used is copied, not the free space. It needs the phone's passcode once, to read as root; the passcode is not logged or saved. The archive is unencrypted and holds everything on the phone. Restore → "Restore everything" writes it back to the same phone on the same Ubuntu Touch version and restarts it. Not available on iodéOS, which encrypts its data. Built, not yet tested on a phone. |
| Restore the identity from a backup | Not available. SP Flash Tool cannot write a factory partitions backup back: the phone refuses a plain write of nvdata (tried on December 7, 2026; the phone kept its IMEI). Write the IMEIs, MAC addresses and serial with Write Identity (service mode, on Ubuntu Touch). |
| Rescue | For a phone that does not start, is stuck on the logo, or whose install failed. It starts from the symptom, checks Setup and the cable, shows how the phone appears on this PC, and for a phone that does start points to Identity, Install OS, Restore or Logs. For one that does not: (1) Read the phone — a read-only copy of the seven factory partitions in download mode, with the phone restarted by hand (hold Power 10–15 s); nothing is written. The copy is saved as a factory partitions backup, and its Bluetooth MAC says which phone it is: the serial of an earlier backup of the same phone, or a name `RESCUE-<MAC>`. (2) Reinstall an OS — Install OS for that phone without it running: always a firmware upgrade, data always erased, IMEIs and calibration kept, typed `INSTALL`, restarted by hand. It needs the backup from step 1 and refuses when any other phone is connected. The package installs slot A; a phone that starts from slot B after an over-the-air update may not be fixed. Every path also lists what to send to Brax support. Writing a device image back and the detailed probe of the design (secure boot state, which system partition is damaged) are not in this build. Run on Linux on a healthy Ubuntu Touch phone restarted at the prompt: the reading recognised it by its MAC, and the install wrote 25 partitions. Not run on a phone that really does not start, nor on Windows. |
| Home, first run, Logs and Settings (light or dark theme) | Available |
| Toolkit updates | The Linux package (AppImage) looks for a newer version on the Brax downloads page, checks the Brax signature and replaces itself; the new version is used from the next start. Can be turned off in Settings. Nothing is sent. Other copies only report a newer version. Not yet tried with a real published update. |

The app does not allocate new IMEIs or generate production identifiers; use only
the identifiers assigned to the phone. Identity backups are saved locally and are
not a backup of photos, apps or the whole phone. Only one device operation runs at
a time, and an operation that does not finish leaves a recovery lock that must be
resolved before the next write.

## Download and start

1. Open [Releases](https://github.com/braxtechnologies/brax-device-toolkit/releases)
   and choose the latest preview.
2. Download `BraxDeviceToolkit-Windows.exe`, or download and extract the entire
   portable ZIP, then run `BraxRepairTool/BraxRepairTool.exe`.
3. If using the ZIP, keep the `_internal` folder beside the executable.
4. Connect the phone and follow the screens in the app.

Python is included; you do not need to install it. The Windows builds are
currently unsigned.

## What else do I need?

| Requirement | What it is used for |
| --- | --- |
| Windows PC (or Linux) and a USB data cable | Run the app and connect the phone |
| Android platform-tools, including ADB | Identify a phone running Android or Ubuntu Touch |
| USB debugging enabled and authorized | Let this computer talk to the phone through ADB |
| Microsoft Edge WebView2 runtime (Windows) | Draws the app window; present on current Windows 10/11 |
| Assigned device identifiers | Supply the IMEIs for a write |
| SP Flash Tool v6 (factory partitions and device image backup only) | Reads the partitions. Found automatically on Linux in `~/Programs/*`, `~/SP_Flash_Tool*` or `<data folder>/tools/*`; on Windows in `%USERPROFILE%\Programs\*`, `%USERPROFILE%\SP_Flash_Tool*`, `%LOCALAPPDATA%\Programs\*`, `%USERPROFILE%\Downloads\SP_Flash_Tool*` or `<data folder>\tools\*`. Elsewhere, set its folder in Settings. |
| Nothing else for the partition layout | The BraX3 download agent and partition table are built into the app (`brax_snwriter/assets/spflash/brax3`) and checked before each backup. An SP Flash package (`*-spflash.zip`) can be chosen instead; it is checked against a `.sha256` or `.md5` file beside it, and without one it is used with a warning. |
| MTK USB driver (Windows) or the udev rules (Linux), same backup | Lets the computer talk to the phone in download mode |

ADB and USB drivers are separate downloads. Extract platform-tools completely and
keep its companion DLLs.

## Using the app

Saved backups and operation records live in `~/BraxDeviceToolkit`
(`%USERPROFILE%\BraxDeviceToolkit` on Windows). Keep backups private and retain them
until you have checked the result after restarting the phone. The older
[Windows guide](WINDOWS-REPAIR-APP.md) describes the previous interface and is
being rewritten for the beta.

## Linux (Debian, Ubuntu, Mint)

Run `./linux/setup.sh` and then `./linux/brax-device-toolkit`. Linux uses `adb`,
`/dev/ttyACM*` ports and udev rules. See the [Linux guide](LINUX.md). Connection
checks and native storage inspection have passed on a BraX3 from Linux; the
identity flows are not yet verified on hardware there.

See [UBUNTU-TOUCH.md](UBUNTU-TOUCH.md) for IMEI service on a BraX3 running Ubuntu Touch.

## For contributors

The experimental [native Python flashing engine](NATIVE-FLASH.md) removes the
vendor executable from storage inspection and the reviewed BaseOS 1.0 installation
path. A full 23-image transfer and readback passed on the test BraX3, and the user
confirmed BaseOS setup after reboot. It still needs the compatible vendor Download Agent and
USB driver. Other firmware packages and phone models are not validated.

Use Python 3.13 (Windows for the packaged build). The window uses pywebview:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe repair_app.py
.\build-repair-exe.ps1 -Python .\.venv\Scripts\python.exe
```

`requirements.txt` contains the runtime dependencies (pyserial for USB serial
communication, pywebview with Qt on Linux and pythonnet on Windows). `requirements-build.txt` adds PyInstaller to create Windows
executables. Neither file is needed by users running the packaged app.

Protocol regression data lives in `tests/fixtures`; it checks packet encoding and
response parsing without a connected phone. The optional diagnostic CLI is
available with `python -m brax_snwriter --help`.

Build outputs are in `dist/release`: standalone EXE, portable ZIP and SHA256SUMS.
GitHub Actions tests and builds pushes and pull requests. A `v*` tag publishes
the artifacts as a preview release. Automated tests do not replace testing on
supported phones and clean Windows installations.

## License

Brax code is MIT licensed. Third-party software and Brax branding have separate
terms. See [LICENSE](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md).
