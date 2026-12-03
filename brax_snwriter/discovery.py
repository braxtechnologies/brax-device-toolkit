"""Read-only USB topology lookup (Windows PnP or Linux sysfs) for an explicitly selected phone."""
import json
import os
from pathlib import Path
import re
import subprocess
from . import profiles
from .platform_support import NO_WINDOW, linux_usb_location


def adb_states(output):
    return {parts[0]: parts[1] for line in output.splitlines()
            if len(parts := line.split()) >= 2 and parts[1] in
            ('device', 'unauthorized', 'offline', 'recovery', 'sideload')}


def debugging_guidance(state):
    if state == 'unauthorized':
        return 'Authorization pending. Unlock the phone and accept Allow USB debugging, then refresh and check again.'
    if state == 'offline':
        return 'Phone is offline. Unlock it, reconnect the USB cable, then refresh and check again.'
    if state:
        return 'Phone is not in normal Android mode. Boot Android before checking USB debugging.'
    return ('Phone not visible to ADB. Enable Developer options and USB debugging, unlock the phone, '
            'and check the data cable/USB driver. If already in META mode, use Detect META phone in Advanced tools.')


def usb_location_from_path(path):
    parts = list(re.finditer(r'USBROOT\((\d+)\)|#USB\((\d+)\)', path))
    if len(parts) < 2 or parts[0].group(1) is None:
        raise ValueError('Windows did not provide a usable USB topology path')
    return str(int(parts[0].group(1))+1)+'-'+'.'.join(p.group(2) for p in parts[1:])


DEVICE_SERIAL = re.compile(r'[A-Za-z0-9]{16}')
OPERATION_NAMES = {'imei': 'IMEI', 'mac': 'MAC address', 'serial': 'serial number'}


def validate_device_serial(value):
    """Identifier of an existing phone (real serials are mixed case). Alphanumeric only,
    so it is safe inside the PowerShell instance id. Writing a new serial uses the
    stricter serial_record.validate_serial."""
    if not isinstance(value, str) or not DEVICE_SERIAL.fullmatch(value):
        raise ValueError('Phone serial must be 16 letters or digits')
    return value


def _supported_profile(fingerprint, operation):
    try:
        profile = profiles.by_fingerprint(fingerprint)
    except ValueError:
        raise ValueError('Unsupported OS: this phone does not run a supported iodéOS or Ubuntu Touch build. '
                         'Emulators and other firmware are not supported.') from None
    if not profile.adb:
        raise ValueError(f'{profile.label} is recognised but cannot be verified through ADB.')
    if operation is not None and operation not in profile.operations:
        raise ValueError(f'{OPERATION_NAMES.get(operation, operation)} service is not yet verified on {profile.label}.')
    return profile


def check_connection(adb, serial, operation='imei'):
    if not serial:
        raise ValueError('Select a phone after Refresh devices. '+debugging_guidance(None))
    validate_device_serial(serial)
    listing = subprocess.check_output([adb,'devices','-l'], text=True, stderr=subprocess.PIPE,
                                     timeout=10, creationflags=NO_WINDOW)
    state = adb_states(listing).get(serial)
    if state != 'device':
        raise ValueError(debugging_guidance(state))
    props = {k:subprocess.check_output([adb,'-s',serial,'shell','getprop',k],
             text=True,stderr=subprocess.PIPE,timeout=10,creationflags=NO_WINDOW).strip()
             for k in ('ro.serialno','ro.build.fingerprint','ro.bootmode')}
    fingerprint = props['ro.build.fingerprint']
    if props['ro.serialno'] != serial:
        raise ValueError('Phone reported a different serial than the selected one. Refresh devices and select it again.')
    profile = _supported_profile(fingerprint, operation)
    if props['ro.bootmode'] != 'normal':
        raise ValueError('Phone is already outside normal mode. Refresh ports and select its META COM port.')
    result = {'serial':serial,'fingerprint':fingerprint,'bootmode':'normal','profile':profile.name}
    if os.name != 'nt':
        return {**result,'usb_location':linux_usb_location(serial)}
    # Serial is restricted to 16 ASCII alphanumeric characters above.
    exe = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    locations = set()
    for pid in ('PID_201C','PID_201D'):
        script = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        script += f"$p=Get-PnpDeviceProperty -InstanceId 'USB\\VID_0E8D&{pid}\\{serial}' -KeyName DEVPKEY_Device_LocationPaths; @($p.Data) | ConvertTo-Json -Compress"
        try:
            raw = subprocess.check_output([str(exe),'-NoProfile','-NonInteractive','-Command',script],
                                          timeout=25,stderr=subprocess.PIPE,creationflags=NO_WINDOW)
        except subprocess.CalledProcessError:
            continue  # no device under this PID
        paths = json.loads(raw.decode('utf-8-sig'))
        if isinstance(paths,str):paths=[paths]
        locations |= {usb_location_from_path(p) for p in paths if 'USBROOT(' in p}
    if len(locations)!=1:
        raise ValueError('USB location is ambiguous; no phone was rebooted')
    return {**result,'usb_location':locations.pop()}
