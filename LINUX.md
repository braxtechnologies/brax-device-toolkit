# Using Brax Device Toolkit on Linux

The toolkit runs from source on Debian, Ubuntu and Linux Mint (x86-64). It's the same
app as the Windows build (0.1.0-beta M1), with the same supported phone (BraX3) and
the same safety checks. iodéOS and Ubuntu Touch are detected; identity backup,
restore, write and verify are available on Ubuntu Touch (IMEI). On iodéOS the
identity backup is read-only over ADB; restore and write are not available there,
because iodéOS has no service (META) mode. The factory partitions backup (a
read-only dump through SP Flash Tool v6) was verified on Linux with iodéOS 7.10. Install OS, PC Setup, Rescue and the Logs bundle come in
later beta builds. This page covers setup and what's different on Linux.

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

Replug the phone after installing the rules.

## SP Flash Tool setup

The factory partitions backup reads proinfo, nvcfg, nvdata, nvram, protect1, protect2
and persist (about 241 MB / 230 MiB, about 1-2 minutes) through SP Flash Tool v6. It is
read-only and the dump is never written back to a phone.

1. Extract the Linux v6 build as a whole folder. The app finds it automatically in
   `~/Programs/*`, `~/SP_Flash_Tool*` or `<data folder>/tools/*` (the data folder is
   `~/BraxDeviceToolkit`). Elsewhere, set its folder in Settings.
2. Keep the phone OS's SP Flash package (`*-spflash.zip`) at hand. If a `.sha256` or
   `.md5` file sits next to it, the app verifies it; otherwise it uses the package
   with a warning.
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
