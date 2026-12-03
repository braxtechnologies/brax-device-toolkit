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
| Identity backup, restore, write and verify (IMEI) on Ubuntu Touch | Available on Linux only. On Windows the app refuses it in this beta, because entering service mode there is not tested yet. |
| Identity backup, restore, write and verify on iodéOS | Not supported in this beta. The phone is detected, but identity operations are refused until reading the identity in service mode has been verified on real hardware. |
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
