"""Host differences between Windows and Linux (Debian, Ubuntu, Mint).

Everything that depends on the host OS lives here so device logic stays shared.
USB locations use pySerial's format on both systems: ``<bus>-<port>[.<port>...]``
optionally followed by ``:<config>.<interface>``. Windows derives it from PnP
location paths; Linux reads it directly from sysfs.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

IS_WINDOWS = os.name == 'nt'
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
ADB_NAME = 'adb.exe' if IS_WINDOWS else 'adb'
SYSFS_USB = Path('/sys/bus/usb/devices')
_SERIAL_PORT = re.compile(r'COM[1-9][0-9]*|/dev/tty(?:ACM|USB)[0-9]+', re.I)


def is_serial_port(value):
    """A Windows COM port or a Linux USB serial device node."""
    return bool(_SERIAL_PORT.fullmatch(value or ''))


def usb_device_location(location):
    """Physical port part of a pySerial location, without the interface suffix."""
    return (location or '').split(':')[0]


def usb_interface(location):
    """Interface number from '1-2:x.1' (Windows) or '1-2:1.1' (Linux), else None."""
    match = re.fullmatch(r'[^:]+:[^.]+\.(\d+)', location or '')
    return int(match.group(1)) if match else None


def port_interface(location, windows=None):
    """Interface number of a serial port's pySerial location.

    Windows names the interface only for a composite device (USBMI in its location path), so a port
    of a device with a single function has no suffix there: that function is interface 0. Linux
    always names it.
    """
    interface = usb_interface(location)
    if interface is None and (IS_WINDOWS if windows is None else windows) and location and ':' not in location:
        return 0
    return interface


def usb_location_from_path(path):
    """pySerial's '<bus>-<port>[.<port>...]' from a Windows PnP location path (…#USBROOT(0)#USB(4))."""
    parts = list(re.finditer(r'USBROOT\((\d+)\)|#USB\((\d+)\)', path))
    if len(parts) < 2 or parts[0].group(1) is None:
        raise ValueError('Windows did not provide a usable USB topology path')
    return str(int(parts[0].group(1))+1)+'-'+'.'.join(p.group(2) for p in parts[1:])


_WINDOWS_SERIAL = re.compile(r'[A-Za-z0-9]{1,32}')


def windows_usb_location(serial, pids=(0x201c, 0x201d), run=subprocess.check_output):
    """Physical USB location of the Android-mode phone whose USB serial is ``serial`` (Windows).

    Reads the PnP location paths of USB\\VID_0E8D&PID_<pid>\\<serial>. Normal-mode PID is 0x201c
    (BaseOS, iodeOS) or 0x201d (Ubuntu Touch). The result matches pySerial's Windows port locations,
    so later META/preloader ports can be tied to the same physical connection.
    """
    if not _WINDOWS_SERIAL.fullmatch(serial or ''):
        raise ValueError('Not a USB serial number: ' + repr(serial))
    exe = Path(os.environ.get('SystemRoot', r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
    locations = set()
    for pid in pids:
        script = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                  f"$p=Get-PnpDeviceProperty -InstanceId 'USB\\VID_0E8D&PID_{pid:04X}\\{serial}' "
                  "-KeyName DEVPKEY_Device_LocationPaths; @($p.Data) | ConvertTo-Json -Compress")
        try:
            raw = run([str(exe), '-NoProfile', '-NonInteractive', '-Command', script],
                      timeout=25, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        except subprocess.CalledProcessError:
            continue  # no device under this PID
        paths = json.loads(raw.decode('utf-8-sig')) if raw.strip() else []
        if isinstance(paths, str):
            paths = [paths]
        locations |= {usb_location_from_path(p) for p in paths if 'USBROOT(' in p}
    if not locations:
        raise ValueError('The phone is visible to ADB, but Windows did not report it as a USB device '
                         '(0e8d:201c/201d). Connect it directly by USB cable and check again.')
    if len(locations) > 1:
        raise ValueError('USB location is ambiguous; no phone was rebooted')
    return locations.pop()


def is_adb(value):
    path = Path(value)
    return (path.is_absolute() and path.is_file() and path.name.lower() == ADB_NAME
            and (IS_WINDOWS or os.access(path, os.X_OK)))


def adb_candidates():
    """Common platform-tools locations, used only when the user typed plain 'adb'."""
    if IS_WINDOWS:
        return [Path('C:/Program Files/platform-tools/adb.exe')]
    home = Path.home()
    paths = [home/'Android/Sdk/platform-tools/adb', home/'platform-tools/adb',
             Path('/usr/lib/android-sdk/platform-tools/adb'), Path('/usr/bin/adb')]
    if os.environ.get('ANDROID_HOME'):
        paths.insert(0, Path(os.environ['ANDROID_HOME'])/'platform-tools/adb')
    return paths


def find_adb(value):
    """Resolve a typed ADB value to an absolute executable path, or None."""
    value = (value or '').strip().strip('"')
    if not value:
        return None
    expanded = os.path.expandvars(os.path.expanduser(value))
    candidate = shutil.which(expanded)
    if candidate:
        return str(Path(candidate).resolve())
    if Path(expanded).is_absolute():
        return str(Path(expanded))
    if value.lower() in ('adb', 'adb.exe'):
        for path in adb_candidates():
            if path.is_file():
                return str(path.resolve())
    return None


def open_folder(path):
    """Show a folder in the desktop file manager without waiting for it."""
    if IS_WINDOWS:
        os.startfile(str(path))
        return
    opener = shutil.which('xdg-open')
    if not opener:
        raise OSError('xdg-open was not found. Open this folder manually: '+str(path))
    subprocess.Popen([opener, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def _read(path):
    try:
        return path.read_text(encoding='ascii', errors='replace').strip()
    except OSError:
        return ''


def linux_usb_location(serial, vid=0x0e8d, pids=(0x201c, 0x201d), root=SYSFS_USB):
    """Physical USB location of the Android-mode phone whose USB serial is ``serial``.

    Reads sysfs only. The returned value matches pySerial's Linux port locations,
    so later META/preloader ports can be tied to the same physical connection.
    Normal-mode PID is 0x201c (BaseOS, iodeOS) or 0x201d (Ubuntu Touch).
    """
    found = []
    for device in Path(root).iterdir() if Path(root).is_dir() else []:
        if ':' in device.name or not re.fullmatch(r'\d+-\d+(?:\.\d+)*', device.name):
            continue
        if (_read(device/'idVendor'), _read(device/'idProduct'), _read(device/'serial')) in \
                {(f'{vid:04x}', f'{pid:04x}', serial) for pid in pids}:
            found.append(device.name)
    if not found:
        raise ValueError('The phone is visible to ADB, but Linux did not report it as a USB device '
                         '(0e8d:201c/201d). Connect it directly by USB cable and check again.')
    if len(found) > 1:
        raise ValueError('USB location is ambiguous; no phone was rebooted')
    return found[0]
