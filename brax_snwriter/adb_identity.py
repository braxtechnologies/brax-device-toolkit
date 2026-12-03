"""Read a phone's identity over ADB (iodéOS, shell user, no root, read-only commands)."""
import re
import struct
import subprocess

from . import discovery, imei as imei_mod, profiles
from .platform_support import NO_WINDOW

TIMEOUT = 10
SHELL_PACKAGE = 'com.android.shell'
_WORD = re.compile(r'\b[0-9a-fA-F]{8}\b')
_BT_MAC = re.compile(r'[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}')


def _words(text):
    if 'Parcel(' not in text:
        raise ValueError('Not a service call result')
    words = []
    for line in text.splitlines():
        m = re.match(r'\s*0x[0-9a-fA-F]+:\s+((?:[0-9a-fA-F]{8}\s+)*)', line)
        if m:
            words += [int(w, 16) for w in m.group(1).split()]
    return words


def _decode_string(words):
    if len(words) < 1:
        return None
    length = words[0]
    if length in (0, 0xFFFFFFFF):
        return None
    if length > 4096 or len(words) - 1 < (length + 1) // 2:
        raise ValueError('Truncated service call result')
    raw = b''.join(struct.pack('<I', w) for w in words[1:])[:length * 2]
    return raw.decode('utf-16-le', 'replace')


def parse_parcel_string(text):
    """String held by a `service call` parcel dump, or None for a null/empty string."""
    words = _words(text)
    if not words:
        raise ValueError('Empty service call result')
    status = words[0]
    if status == 0:
        return _decode_string(words[1:])
    if status == 0xFFFFFFFE:
        # exception parcel: a string (the message) follows the status word
        message = None
        try:
            message = _decode_string(words[1:])
        except ValueError:
            pass
        raise ValueError('Phone service raised an exception' + (': ' + message if message else ''))
    raise ValueError('Phone service returned status %08x' % status)


def _run(runner, adb, serial, *args):
    try:
        done = runner([adb, '-s', serial, 'shell', *args], capture_output=True, text=True,
                      timeout=TIMEOUT, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise ValueError('ADB did not answer in time') from None
    except OSError:
        raise ValueError('ADB not found') from None
    if done.returncode != 0:
        raise ValueError('adb command failed: ' + ' '.join(args))
    return done.stdout


def _read_imei(runner, adb, serial, slot):
    out = _run(runner, adb, serial, 'service', 'call', 'iphonesubinfo', '4',
               'i32', str(slot), 's16', SHELL_PACKAGE)
    value = parse_parcel_string(out)
    if value is None or not value.strip():
        return None
    return imei_mod.validate_imei(value.strip())


def read_bt_mac(adb, serial, *, runner=subprocess.run):
    """The phone's Bluetooth MAC (upper case), or None when it reports none. Read-only."""
    bt = _run(runner, adb, serial, 'settings', 'get', 'secure', 'bluetooth_address').strip()
    if not bt or bt.lower() == 'null':
        return None
    if _BT_MAC.fullmatch(bt):
        return bt.upper()
    raise ValueError('The phone returned an unreadable Bluetooth address')


def read_identity(adb, serial, *, runner=subprocess.run):
    serial = discovery.validate_device_serial(serial)
    reported = _run(runner, adb, serial, 'getprop', 'ro.serialno').strip()
    if reported != serial:
        raise ValueError('The phone reports a different serial number')
    fingerprint = _run(runner, adb, serial, 'getprop', 'ro.build.fingerprint').strip()
    if not profiles.IODEOS.matches(fingerprint):
        raise ValueError('This phone is not running a supported iodéOS build')
    imei1 = _read_imei(runner, adb, serial, 0)
    if imei1 is None:
        raise ValueError('The phone did not report an IMEI for slot 1')
    imei2 = _read_imei(runner, adb, serial, 1)
    bt_mac = read_bt_mac(adb, serial, runner=runner)
    return {'serial': serial, 'fingerprint': fingerprint, 'imei1': imei1, 'imei2': imei2,
            'bt_mac': bt_mac}
