# Using Brax Device Toolkit on Linux

The toolkit runs from source on Debian, Ubuntu and Linux Mint (x86-64). It's the same
app as the Windows build (0.1.0-beta M1), with the same supported phone (BraX3) and
the same safety checks. iodéOS and Ubuntu Touch are detected; identity backup,
restore, write and verify are available on Ubuntu Touch (IMEI). On iodéOS the
identity backup is read-only over ADB; restore and write are not available there,
because iodéOS has no service (META) mode. The factory partitions backup (a
read-only dump through SP Flash Tool v6) was verified on Linux with iodéOS 7.10. Install OS (an iodéOS or Ubuntu Touch SP Flash package written
through SP Flash Tool v6) was tried on Linux on December 4, 2026: Ubuntu Touch 0.9.8-beta with data erased, and
iodéOS 7.10 over iodéOS 7.10 with data kept. Rescue (read a phone that does not start in download mode, then reinstall its OS with a firmware upgrade) was run on Linux on December 7, 2026 on a healthy Ubuntu Touch phone restarted at the prompt; the same day a Rescue read identified a phone that really did not start (BraX320250600466, stuck after a stopped write) and the restore below brought it back. Restore a device image (Backup & Restore → Restore: every system partition from your device image, the partition table and first-stage loader built into the app, no OS package) was run on Linux on December 7, 2026: from Ubuntu Touch back to an iodéOS 7.10 image, which started by itself. The Setup screen checks ADB & fastboot, SP Flash Tool and the udev rules and can install
each of them. This page covers setup and what's different on Linux.

**Status:** Linux support is new. On November 18, 2026, these steps passed on a
BraX3 running BaseOS 1.0 (Android 16), connected to a Linux Mint 22.3 PC at USB 2
high speed:

- ADB detection and the Install OS phone check
- Looking up the phone's USB location (`3-4`) in sysfs. The same location was
  matched after the phone switched to preloader mode.
- The powered-off preloader handshake on `/dev/ttyACM0` (`hw_code 0x1209`)
- Native storage inspection: the stock Download Agent loaded into RAM, the 233 GiB
  eMMC and its 68-partition table were read, and the reboot command was accepted.
  The phone then booted normally.

Not yet verified from Linux with this build: the Ubuntu Touch factory partitions dump (it needs a manual restart), META entry and return, identifier repair and record
backup (these need BaseOS build 58 / P18), native BaseOS installation and SP Flash
Tool flashing. Check results carefully after the first runs of those flows.

## Requirements

| Requirement | Debian / Ubuntu / Mint |
| --- | --- |
| Python 3.11+ with venv | `sudo apt install python3 python3-venv` (the window uses pywebview with Qt from pip; no Tk needed) |
| Qt runtime libraries | `sudo apt install libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-image0 libxcb-render-util0 libxcb-shape0 libxcb-randr0 libxcb-xinerama0 libnss3` (the setup script lists the missing ones) |
| ADB | `sudo apt install adb`, or Android SDK platform-tools (`~/Android/Sdk/platform-tools/adb` is found automatically) |
| USB/serial access | udev rules in `linux/70-brax3.rules` (installed by the setup script) |
| SP Flash Tool (optional; needed for the factory partitions backup) | The **Linux** v6 build, extracted as a whole folder; the Windows build does not run here. See [SP Flash Tool setup](#sp-flash-tool-setup) |

No USB drivers are needed: the kernel's `cdc_acm` driver exposes the preloader,
BROM and META ports as `/dev/ttyACM*`.

## Setup

```sh
git clone https://github.com/braxtechnologies/brax-device-toolkit.git
cd brax-device-toolkit
./linux/setup.sh            # creates .venv, checks Qt libraries, offers udev rules and a menu entry
./linux/brax-device-toolkit # start the app
```

The setup script asks before running anything with `sudo`. If you prefer to do it by hand:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sudo install -m 0644 linux/70-brax3.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
.venv/bin/python repair_app.py   # or ./linux/brax-device-toolkit
```

To run `adb` and `fastboot` in a terminal, use the Fix of "ADB & fastboot in the terminal (bash)" on the
Setup screen. It adds the platform-tools folder the app installed to `PATH` in `~/.bashrc`, between
`# >>> Brax Device Toolkit: adb and fastboot >>>` and `# <<< Brax Device Toolkit <<<`. A second Fix
replaces that block; delete the block to undo it. Open a new terminal afterwards. Only bash reads it:
for zsh or fish, add the same folder to your shell's own file.

Replug the phone after installing the rules.

## Building the Linux package (AppImage)

`linux/build-appimage.sh` builds `dist/release/BraxDeviceToolkit-x86_64.AppImage` and its
`SHA256SUMS.txt`. It creates its own build environment under `dist/`, bundles Python, the
toolkit and PySide6 (Qt, LGPL v3) with PyInstaller, and wraps the folder with appimagetool
1.9.0, which it downloads from the AppImage project and checks against a pinned SHA-256.
SP Flash Tool, platform-tools and OS images are not bundled; the Setup screen installs them.
The udev rules are inside the package and are installed from the Setup screen.

Built on December 7, 2026 on Linux Mint 22 (about 190 MB). Started from the package without a visible window: the interface loaded from inside the bundle and the Setup check answered through the bridge. Not yet used with a phone, nor started on another PC or distribution.

### Updates

A toolkit started from the AppImage updates itself. When it starts, and every 6 hours while it is
open, it reads `https://download.os-source.co/brax3/toolkit/`; nothing is sent. A newer version is
downloaded, checked against the Brax minisign key built into the app (the signature must name exactly
that toolkit version) and put in place of the AppImage file. The new version is used from the next
start; a banner offers "Restart now". The file is never replaced while an operation on a phone runs,
and the previous package is kept in `~/BraxDeviceToolkit/updates/`. Settings has "Automatic / Off" and
"Check now". A copy started from source with `./linux/brax-device-toolkit` only reports that a newer
version exists.

For this to work the AppImage must be in a folder you can write to (not `/opt` or `/usr`).

### Jenkins

`jenkins/build.pipeline` is the pipeline for a Jenkins job ("Pipeline script from SCM"). It runs
the tests and `linux/build-appimage.sh` inside the container of `jenkins/Dockerfile` (Debian 12, so
the package starts on Debian 12, Ubuntu 24.04, Linux Mint 22 and newer), checks what is in the package, signs it with the Brax minisign key
(`brax_minisign_key`, `brax_minisign_key_pass`) and, only when `PUBLISH_ARTIFACTS` is ticked,
uploads it with `download-server-ssh` to `brax3/toolkit/<version>/` on download.os-source.co and
compares what the server then serves with what was built. A version that is already published is
not replaced unless `ALLOW_REPLACE` is ticked. Before building, the pipeline checks that the Jenkins
signing key is the one built into the toolkit: installed toolkits accept an update from no other key.

The pipeline has not been run in Jenkins yet. Its test, build, check and sign steps were run by hand
on December 7, 2026 in the same container (signing with a throwaway key), and the package built
there started on Linux Mint 22. The upload step has not been tried.

## SP Flash Tool setup

The factory partitions backup reads proinfo, nvcfg, nvdata, nvram, protect1, protect2
and persist (about 241 MB / 230 MiB, about 1-2 minutes) through SP Flash Tool v6. It is
read-only and the dump is never written back to a phone.

1. Extract the Linux v6 build as a whole folder. The app finds it automatically in
   `~/Programs/*`, `~/SP_Flash_Tool*` or `<data folder>/tools/*` (the data folder is
   `~/BraxDeviceToolkit`). Elsewhere, set its folder in Settings.
2. No OS package is needed: the BraX3 download agent and partition table are built into
   the app. You can still choose an SP Flash package (`*-spflash.zip`) instead. If a
   `.sha256` or `.md5` file sits next to it, the app verifies it; otherwise it uses the
   package with a warning.
3. Install the udev rules (`linux/70-brax3.rules`, see Setup) so the download-mode
   port is accessible, and replug the phone.

iodéOS phones restart into download mode by themselves over ADB. When developer mode
(ADB) is on, an Ubuntu Touch phone restarts by itself once its screen is unlocked (the app
asks you to unlock it, or to hold Power, and catches the phone either way); otherwise the
app asks for a manual restart: hold Power until the phone turns off. The automatic restart
applies to the factory partitions backup and to entering service mode for the identity
backup, restore and write. Restart & verify, and the check after a restore, still ask for
a manual restart: the phone has just left service mode and is not back on ADB yet. SP Flash reads the
first phone that enters download mode, so on Ubuntu Touch the backup is refused unless
that phone is the only one connected. On iodéOS the Bluetooth MAC read over ADB before
the restart must match the one in the dump, otherwise nothing is saved as a verified
backup. The dump is
saved in `~/BraxDeviceToolkit/dumps/<record>/` (owner-only permissions) with a
manifest and a sha256 per partition.

The device image backup reads every partition except user data the same way (64
partitions, about 10.6 GiB, about 10-20 minutes) into `~/BraxDeviceToolkit/images/<record>/`.
The My data backup needs no SP Flash Tool: it copies your files over ADB into
`~/BraxDeviceToolkit/mydata/<record>/`; on Ubuntu Touch turn on Developer mode first.

The support bundle (Logs & Support → Device logs) also reads over ADB only: it saves the
phone's logs as one zip in `~/BraxDeviceToolkit/support/` after you review them. Nothing
is uploaded.

## Differences from Windows

| Topic | Windows | Linux |
| --- | --- | --- |
| ADB executable | `adb.exe` | `adb` (found on `PATH` or in common SDK folders) |
| META / boot ports | `COM11` | `/dev/ttyACM1` |
| USB location of the phone | PowerShell PnP location paths | sysfs (`/sys/bus/usb/devices`), e.g. `1-4` or `3-1.2` |
| SP Flash Tool | `SPFlashToolV6.exe`; `-p` takes a COM port | `SPFlashToolV6` (or `SPFlashToolV6.sh`); `-p` takes the USB location, e.g. `1-4` |
| Records folder | `%USERPROFILE%\BraxDeviceToolkit` | `~/BraxDeviceToolkit` |

## Troubleshooting

- **Permission denied on `/dev/ttyACM*`:** install the udev rules and replug the phone,
  or add yourself to `dialout` (`sudo usermod -aG dialout $USER`, then log out and in).
- **META entry or the preloader handshake times out:** ModemManager may be probing the
  port. The udev rules tell it to ignore vendor `0e8d`. If it still interferes, run
  `sudo systemctl stop ModemManager` while servicing the phone.
- **`adb devices` shows `no permissions`:** the udev rules are missing or the phone
  was not replugged after installing them.
- **USB location changed between steps:** keep the phone on the same physical port and
  avoid USB hubs that re-enumerate. Some USB 3 ports put the phone on a different bus
  when it changes mode; if that happens, use a USB 2 port.
- **Native flashing requires a root-hub port:** the experimental native engine
  accepts locations like `1-4`, not hub locations like `1-4.2`. This also applies on Windows.
