"""The Lomiri session of an Ubuntu Touch phone over ADB: screen lock state and a session restart.

Verified on a BraX3 with Ubuntu Touch 0.9.8 and developer mode on (ADB shell as the phablet user):
`adb reboot` is refused there ("Interactive authentication required"), but the session's own
com.lomiri.Shell.Session.Reboot works while the screen is unlocked. While it is locked, Reboot
returns normally and does nothing, so callers check IsLocked first and confirm the restart by
watching the phone leave USB. Right after boot com.lomiri.Shell may not exist yet
(org.freedesktop.DBus.Error.ServiceUnknown): that reads as "not available".

The remote shell command is a fixed string; only the method name varies, from METHODS. Nothing
user-controlled reaches the phone's shell, and the serial is validated before adb runs.
"""
import re
import subprocess

from .discovery import validate_device_serial
from .platform_support import NO_WINDOW

TIMEOUT = 10
METHODS = frozenset({'IsLocked', 'Reboot'})
SESSION_CALL = ('export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus; '
                'dbus-send --session --print-reply --dest=com.lomiri.Shell /com/lomiri/Shell/Session '
                'com.lomiri.Shell.Session.')
_BOOLEAN = re.compile(r'^\s*boolean (true|false)\s*$', re.M)
_ERROR = re.compile(r'^Error \S+', re.M)


def _call(adb, serial, method, runner):
    """(ok, output) of one session method call; ok is False on any adb or D-Bus error."""
    if method not in METHODS:
        raise ValueError(f'Session method not allowed: {method}')
    serial = validate_device_serial(serial)
    try:
        done = runner([adb, '-s', serial, 'shell', SESSION_CALL + method], capture_output=True, text=True,
                      timeout=TIMEOUT, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False, ''
    output = f'{done.stdout or ""}\n{done.stderr or ""}'
    if done.returncode != 0 or _ERROR.search(output):
        return False, output
    return True, done.stdout or ''


def is_locked(adb, serial, *, runner=subprocess.run):
    """True or False from the session, or None when ADB or the session is unavailable or unreadable."""
    ok, output = _call(adb, serial, 'IsLocked', runner)
    if not ok:
        return None
    answers = _BOOLEAN.findall(output)
    if len(answers) != 1:
        return None
    return answers[0] == 'true'


def request_reboot(adb, serial, *, runner=subprocess.run):
    """True if the session accepted the Reboot call. This does not prove that the phone restarts."""
    ok, _ = _call(adb, serial, 'Reboot', runner)
    return ok
