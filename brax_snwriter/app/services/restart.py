"""Automatic restart of an Ubuntu Touch phone that exposes ADB (developer mode on).

Ubuntu Touch enters service mode and download mode only while it starts, and `adb reboot` is refused
there, so the jobs used to ask the user to hold Power. When the selected phone is listed by
`adb devices` as `device`, its Lomiri session can restart it instead (ut_session), but only while
the screen is unlocked: a locked phone ignores the request. So the screen is checked first (the
job waits for the user to unlock it, with the awaiting_unlock flag), the request goes only to the
selected serial, and the restart counts only once the phone has left ADB within a few seconds.

The callers start watching for the phone (the preloader watch, or SP Flash Tool) before the unlock
wait, so a Power restart during that wait is caught at once; the unlock prompt offers both. The wait
is capped by UNLOCK_TIMEOUT and by the time left in the caller's window (unlock_time).

Every function here answers False when the automatic restart is unavailable, refused, stopped or not
confirmed; the caller then shows the manual prompt for the rest of its window.
"""
import subprocess
import time

from brax_snwriter import profiles, ut_session
from brax_snwriter.discovery import adb_states, validate_device_serial
from brax_snwriter.platform_support import NO_WINDOW

UNLOCK_TIMEOUT = 60     # longest wait for the user to unlock the screen; then the manual prompt
CONFIRM_TIMEOUT = 12    # seconds for the phone to leave ADB after the restart request
POLL = 2.0
CONFIRM_POLL = 0.5
ADB_TIMEOUT = 10
UNLOCK_MESSAGE = "Unlock the phone's screen and it restarts by itself, or hold Power to restart it now."
RESTARTING = 'Restarting the phone'
NOT_RESTARTED = 'The phone did not restart by itself'


def unlock_time(left, reserve=0.0):
    """How long to wait for the unlock when `left` seconds remain in the caller's window.

    The confirm time and `reserve` (time the caller still needs before the restart) are kept free, and
    the wait is never longer than UNLOCK_TIMEOUT.
    """
    return max(0.0, min(UNLOCK_TIMEOUT, left - CONFIRM_TIMEOUT - reserve))


def _stopped(ctx, stop):
    return ctx.cancelled or (stop is not None and stop.is_set())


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

    def wait_unlocked(self, ctx, adb, serial, timeout, stop=None, deadline=None):
        """True once the screen is unlocked. False on an unknown state, a timeout, a cancel or a stop.

        deadline (epoch seconds) is sent with the awaiting_unlock flag for the screens' countdown.
        """
        if _stopped(ctx, stop):  # a late call after a stop or cancel asks nothing and shows nothing
            return False
        locked = ut_session.is_locked(adb, serial, runner=self._runner)
        if locked is not True:
            return locked is False
        if timeout <= 0 or _stopped(ctx, stop):
            return False
        ctx.awaiting_unlock(True, deadline=deadline)
        ctx.log({'msg': UNLOCK_MESSAGE, 'level': 'warn'})
        try:
            until = self._clock() + timeout
            while True:
                if _stopped(ctx, stop) or self._clock() >= until:
                    return False
                self._pause(stop, self._poll)
                if _stopped(ctx, stop):
                    return False
                locked = ut_session.is_locked(adb, serial, runner=self._runner)
                if locked is not True:
                    return locked is False
        finally:
            ctx.awaiting_unlock(False)

    def ready(self, ctx, device, adb, *, unlock_timeout=UNLOCK_TIMEOUT, stop=None, deadline=None):
        """The phone can be restarted now: Ubuntu Touch, listed by ADB, screen unlocked."""
        if _stopped(ctx, stop):
            return False
        return self.applies(device, adb) and self.wait_unlocked(ctx, adb, device['serial'], unlock_timeout, stop,
                                                               deadline)

    def restart(self, ctx, device, adb, *, gone=None, confirm_timeout=CONFIRM_TIMEOUT, may_reboot=None,
                stop=None):
        """Sends the restart to the selected serial and confirms that the phone left. Call after ready().

        may_reboot is asked right before the request (the caller's last chance to refuse, e.g. after a
        cancel); by default a cancelled job refuses.
        """
        serial = device['serial']
        if _stopped(ctx, stop):
            return False
        if may_reboot is not None:
            if not may_reboot():
                return False
        elif ctx.cancelled:
            return False
        # Remaining window: a cancel, the preloader being seen or the end of the watch can still come
        # between may_reboot() and the phone receiving the request (one adb call, at most TIMEOUT s).
        # The request is not withdrawn then. That is safe: the read cannot start before the phone
        # restarts, a phone that is already restarting (Power, or caught) has no session to answer, and
        # a cancelled job only stops waiting; nothing is written by a restart.
        gone = gone or (lambda: self.adb_gone(adb, serial))
        ctx.restart_requested()
        sent = ut_session.request_reboot(adb, serial, runner=self._runner)
        if sent:
            ctx.log({'msg': RESTARTING, 'level': 'info'})
        deadline = self._clock() + confirm_timeout
        while True:
            if gone():
                if not sent:
                    ctx.log({'msg': RESTARTING, 'level': 'info'})
                return True
            if stop is not None and stop.is_set():
                return False  # the caller's watch ended; it decides what to show
            if self._clock() >= deadline:
                break
            self._pause(stop, self._confirm_poll)
        ctx.log({'msg': NOT_RESTARTED, 'level': 'warn'})
        return False

    def auto_restart(self, ctx, device, adb, *, gone=None, unlock_timeout=UNLOCK_TIMEOUT,
                     confirm_timeout=CONFIRM_TIMEOUT, may_reboot=None, stop=None, deadline=None):
        """ready() then restart(): True only when the phone was restarted and seen leaving."""
        return (self.ready(ctx, device, adb, unlock_timeout=unlock_timeout, stop=stop, deadline=deadline)
                and self.restart(ctx, device, adb, gone=gone, confirm_timeout=confirm_timeout,
                                 may_reboot=may_reboot, stop=stop))


def auto_restart(ctx, device, adb, *, gone=None, unlock_timeout=UNLOCK_TIMEOUT, confirm_timeout=CONFIRM_TIMEOUT,
                 may_reboot=None, stop=None, deadline=None, **options):
    """AutoRestart(**options).auto_restart(...); False means: keep the manual restart prompt."""
    return AutoRestart(**options).auto_restart(ctx, device, adb, gone=gone, unlock_timeout=unlock_timeout,
                                               confirm_timeout=confirm_timeout, may_reboot=may_reboot, stop=stop,
                                               deadline=deadline)
