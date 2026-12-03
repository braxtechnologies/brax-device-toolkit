# Brax Device Toolkit

A desktop app (Windows and Linux) for maintaining a supported BraX3 phone. It
detects the phone, shows which operating system it runs, and backs up, restores,
writes and verifies the phone's identity records.

**This is the 0.1.0-beta (M1) preview.** The window is a new interface; OS
installation, formatting and PC setup are not part of this build.

## What 0.1.0-beta M1 can do

| Area | Status in this build |
| --- | --- |
| Supported phone | BraX3 only. Any other phone is shown as unsupported. |
| OS detection | iodéOS and Ubuntu Touch are detected. Any other OS gets an Unsupported state with its reason. |
| Identity backup, restore, write and verify (IMEI) on Ubuntu Touch | Available on Linux only. On Windows the app refuses it in this beta, because entering service mode there is not tested yet. When developer mode (ADB) is on, an Ubuntu Touch phone restarts by itself to enter service mode once its screen is unlocked (you may also hold Power); otherwise the app asks for a manual restart. Restart & verify and the check after a restore still ask for a manual restart, because the phone has just left service mode and is not back on ADB yet. |
| Identity backup on iodéOS (over ADB) | Read-only; the phone does not restart. Reads the serial, IMEI SIM 1/2 and Bluetooth MAC through USB debugging on iodéOS 7.10 builds the app recognises. |
| Identity restore and write on iodéOS | Not available: iodéOS has no service (META) mode. |
| Factory partitions backup | Read-only dump of proinfo, nvcfg, nvdata, nvram, protect1, protect2 and persist (about 241 MB / 230 MiB, about 1-2 minutes) through the vendor SP Flash Tool v6. Also decodes the factory Wi-Fi and Bluetooth MAC from nvdata. On Ubuntu Touch only that phone may be connected, and it restarts into download mode by itself when developer mode (ADB) is on and its screen is unlocked (holding Power works too; otherwise the app asks for a manual restart); on iodéOS the dump is matched to the phone by its Bluetooth MAC. Verified on Linux with iodéOS 7.10; Windows is untested; the Ubuntu Touch dump is pending a hardware test. |
| Install OS, PC Setup, Rescue and Logs bundle | Not in this build; they come in later beta builds |
| Home, first run, Logs and Settings (light or dark theme) | Available |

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
| SP Flash Tool v6 (factory partitions backup only) | Reads the partitions. Found automatically on Linux in `~/Programs/*`, `~/SP_Flash_Tool*` or `<data folder>/tools/*`; on Windows in `%USERPROFILE%\Programs\*`, `%USERPROFILE%\SP_Flash_Tool*`, `%LOCALAPPDATA%\Programs\*`, `%USERPROFILE%\Downloads\SP_Flash_Tool*` or `<data folder>\tools\*`. Elsewhere, set its folder in Settings. |
| The phone OS's SP Flash package (`*-spflash.zip`), same backup | Tells the tool the partition layout. It is checked against a `.sha256` or `.md5` file beside it; without one it is used with a warning. |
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
