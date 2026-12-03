"""Automatic restart of an Ubuntu Touch phone that exposes ADB (developer mode on).

Ubuntu Touch enters service mode and download mode only while it starts, and `adb reboot` is refused
there, so the jobs used to ask the user to hold Power. When the selected phone is listed by
`adb devices` as `device`, its Lomiri session can restart it instead (ut_session), but only while
the screen is unlocked: a locked phone ignores the request. So the screen is checked first (the
job waits for the user to unlock it, with the awaiting_unlock flag), the request goes only to the
selected serial, and the restart counts only once the phone has left ADB within a few seconds.

Every function here answers False when the automatic restart is unavailable, refused or not
confirmed; the caller then keeps today's manual prompt. Nothing here prompts for Power itself.
"""
import subprocess
import time

from brax_snwriter import profiles, ut_session
from brax_snwriter.discovery import adb_states, validate_device_serial
from brax_snwriter.platform_support import NO_WINDOW

UNLOCK_TIMEOUT = 120    # seconds to wait for the user to unlock the screen
RELOCK_TIMEOUT = 45     # the same wait when the screen locked again after an earlier unlock
CONFIRM_TIMEOUT = 12    # seconds for the phone to leave ADB after the restart request
POLL = 2.0
CONFIRM_POLL = 0.5
ADB_TIMEOUT = 10
UNLOCK_MESSAGE = "Unlock the phone's screen; it will restart automatically."
RESTARTING = 'Restarting the phone'
NOT_RESTARTED = 'The phone did not restart by itself'


class AutoRestart:
    """The automatic restart, with every phone-facing call and the clock replaceable in tests."""

    def __init__(self, runner=subprocess.run, *, poll=POLL, confirm_poll=CONFIRM_POLL, clock=time.monotonic,
                 sleep=None):
        self._runner = runner
        self._poll = poll
        self._confirm_poll = confirm_poll
        self._clock = clock
        self._sleep = sleep

    def _pause(self, stop, seconds):
        if self._sleep is not None:
            self._sleep(seconds)
        elif stop is not None:
            stop.wait(seconds)
        else:
            time.sleep(seconds)

    # --- ADB --------------------------------------------------------------------------------

    def listed(self, adb, serial):
        """True when `adb devices` lists the serial as a ready device, False when not, None if unknown."""
        try:
            serial = validate_device_serial(serial)
            done = self._runner([adb, 'devices'], capture_output=True, text=True, timeout=ADB_TIMEOUT,
                                creationflags=NO_WINDOW)
        except (ValueError, OSError, subprocess.SubprocessError):
            return None
        if done.returncode != 0:
            return None
        return adb_states(done.stdout or '').get(serial) == 'device'

    def adb_gone(self, adb, serial):
        """The phone's ADB serial is no longer listed (an adb failure is not taken as gone)."""
        return self.listed(adb, serial) is False

    def applies(self, device, adb):
        """An Ubuntu Touch phone that is reachable over ADB right now."""
        if not adb or not device or not device.get('serial'):
            return False
        try:
            profile = profiles.by_fingerprint(device.get('fingerprint'))
        except ValueError:
            return False
        if profile.name != profiles.UBUNTU_TOUCH.name:
            return False
        return self.listed(adb, device['serial']) is True

    # --- steps ------------------------------------------------------------------------------

    def wait_unlocked(self, ctx, adb, serial, timeout, stop=None):
        """True once the screen is unlocked. False on an unknown state, a timeout, a cancel or a stop."""
        locked = ut_session.is_locked(adb, serial, runner=self._runner)
        if locked is not True:
            return locked is False
        ctx.awaiting_unlock(True)
        ctx.log({'msg': UNLOCK_MESSAGE, 'level': 'warn'})
        try:
            deadline = self._clock() + timeout
            while True:
                if ctx.cancelled or (stop is not None and stop.is_set()) or self._clock() >= deadline:
                    return False
                self._pause(stop, self._poll)
                if ctx.cancelled or (stop is not None and stop.is_set()):
                    return False
                locked = ut_session.is_locked(adb, serial, runner=self._runner)
                if locked is not True:
                    return locked is False
        finally:
            ctx.awaiting_unlock(False)

    def ready(self, ctx, device, adb, *, unlock_timeout=UNLOCK_TIMEOUT, stop=None):
        """The phone can be restarted now: Ubuntu Touch, listed by ADB, screen unlocked."""
        return self.applies(device, adb) and self.wait_unlocked(ctx, adb, device['serial'], unlock_timeout, stop)

    def restart(self, ctx, device, adb, *, gone=None, confirm_timeout=CONFIRM_TIMEOUT, may_reboot=None,
                stop=None):
        """Sends the restart to the selected serial and confirms that the phone left. Call after ready().

        may_reboot is asked right before the request (the caller's last chance to refuse, e.g. after a
        cancel); by default a cancelled job refuses.
        """
        serial = device['serial']
        if may_reboot is not None:
            if not may_reboot():
                return False
        elif ctx.cancelled:
            return False
        gone = gone or (lambda: self.adb_gone(adb, serial))
        ctx.restart_requested()
        sent = ut_session.request_reboot(adb, serial, runner=self._runner)
        if sent:
            ctx.log({'msg': RESTARTING, 'level': 'info'})
        deadline = self._clock() + confirm_timeout
        while self._clock() < deadline and not (stop is not None and stop.is_set()):
            self._pause(stop, self._confirm_poll)
            if gone():
                if not sent:
                    ctx.log({'msg': RESTARTING, 'level': 'info'})
                return True
        ctx.log({'msg': NOT_RESTARTED, 'level': 'warn'})
        return False

    def auto_restart(self, ctx, device, adb, *, gone=None, unlock_timeout=UNLOCK_TIMEOUT,
                     confirm_timeout=CONFIRM_TIMEOUT, may_reboot=None, stop=None):
        """ready() then restart(): True only when the phone was restarted and seen leaving."""
        return (self.ready(ctx, device, adb, unlock_timeout=unlock_timeout, stop=stop)
                and self.restart(ctx, device, adb, gone=gone, confirm_timeout=confirm_timeout,
                                 may_reboot=may_reboot, stop=stop))


def auto_restart(ctx, device, adb, *, gone=None, unlock_timeout=UNLOCK_TIMEOUT, confirm_timeout=CONFIRM_TIMEOUT,
                 may_reboot=None, stop=None, **options):
    """AutoRestart(**options).auto_restart(...); False means: keep the manual restart prompt."""
    return AutoRestart(**options).auto_restart(ctx, device, adb, gone=gone, unlock_timeout=unlock_timeout,
                                               confirm_timeout=confirm_timeout, may_reboot=may_reboot, stop=stop)
