"""Entering and leaving META service mode from a job, shared by the identity services.

These wrap the engine's verified transitions (device_connection) and only report through the
job context; they never write a record.
"""
import threading
import time
from contextlib import contextmanager

from brax_snwriter import platform_support, profiles
from brax_snwriter.app.jobs import JobCancelled, NothingWritten
from brax_snwriter.app.services import restart
from brax_snwriter.device_connection import WaitCancelled, boot_meta, boot_meta_from_preloader, return_normal
from brax_snwriter.discovery import check_connection
from brax_snwriter.platform_support import usb_device_location

# Without ADB (Ubuntu Touch) service mode is entered from the preloader on the phone's USB port.
# The device monitor learns that port from sysfs on Linux and, on Windows, from the PnP location
# paths of the phone while ADB lists it (developer mode). Without it the entry stops before any restart.
UNKNOWN_PORT = 'The USB port of this phone is not known. Unplug it, plug it in again and retry.'
UNKNOWN_PORT_WINDOWS = ('The USB port of this phone is not known. On Windows it is found while the phone is '
                        'listed by ADB: turn on developer mode on the phone, allow this PC, then retry.')

_STATE_TEXT = {
    'reboot_requested': 'Restarting the phone into service mode',
    'waiting_for_restart': 'Waiting for the phone to restart',
    'preloader_acknowledged': 'The phone answered; asking it for service mode',
    'meta_verified': 'Service mode verified',
    'normal_reboot_requested': 'Restarting the phone into normal mode',
    'waiting_for_normal_boot': 'Waiting for the phone to finish starting',
}


def _reporter(ctx):
    def report(event):
        state = event.get('state', '')
        if state.endswith('_pending'):
            return  # repeated many times a second while a port appears; not useful to the user
        ctx.log({'msg': _STATE_TEXT.get(state, state.replace('_', ' ').capitalize()), 'level': 'info'})
    return report


def platform_refusal(profile):
    """Why this PC cannot run identity operations for the profile, or None.

    None on both Windows and Linux: a phone whose USB port is unknown is stopped in enter_meta,
    before anything is sent to it.
    """
    return None


def profile_for(device):
    """The firmware profile of a device snapshot, looked up by its fingerprint (fail closed)."""
    return profiles.by_fingerprint((device or {}).get('fingerprint'))


@contextmanager
def monitor_paused(monitor):
    """Stops device polling while a job owns the USB link."""
    if monitor is not None:
        monitor.pause()
    try:
        yield
    finally:
        if monitor is not None:
            monitor.resume()


SERVICE_MODE_HINT = ('If the phone screen stays dark, the phone is still in service mode: '
                     'hold the power button until it restarts.')


@contextmanager
def service_mode_hint():
    """Re-raises a failure with its message ending in how to restart a phone left in service mode.

    For read-only flows that keep no session after a failure, so the screen offers no way back.
    """
    try:
        yield
    except (NothingWritten, JobCancelled):
        raise
    except Exception as exc:  # noqa: BLE001 - every failure may leave the phone in service mode
        if SERVICE_MODE_HINT in str(exc):
            raise
        message = f'{(str(exc) or type(exc).__name__).rstrip(". ")}. {SERVICE_MODE_HINT}'
        try:
            hinted = type(exc)(message)
        except Exception:  # noqa: BLE001 - an exception type that needs other arguments
            hinted = RuntimeError(message)
        raise hinted from exc


def nothing_written(message):
    """NothingWritten whose message ends by saying so."""
    return NothingWritten(f'{str(message).rstrip(". ")}. Nothing was written to the phone.')


@contextmanager
def nothing_written_on_error():
    """Reports any failure inside the block as NothingWritten. The block must not write records."""
    try:
        yield
    except NothingWritten:
        raise
    except JobCancelled as exc:
        exc.nothing_written = True    # the runner then leaves no recovery lock behind
        raise
    except Exception as exc:  # noqa: BLE001 - every failure before a write is reported the same way
        raise nothing_written(exc) from exc


# How long the preloader is watched for (boot_meta_from_preloader's timeout); the prompts count down to it.
META_WINDOW = 120


def enter_meta(ctx, device, profile, adb, operation='imei', *, restarter=None):
    """Boots the phone into META and verifies its identity. Returns {'port', 'usb_location'}.

    Without ADB in the profile (Ubuntu Touch) the phone enters META only while it starts, so the
    preloader is watched for META_WINDOW seconds while the phone restarts. If it is reachable over ADB
    anyway (developer mode), it is restarted automatically once its screen is unlocked
    (services/restart); otherwise, or if that restart does not happen, the user is asked to restart it
    by hand. A Power restart is caught at any time during the watch.
    """
    serial = device['serial']
    report = _reporter(ctx)
    if profile.adb:
        if not adb:
            raise ValueError('ADB was not found. Set it up on the Setup screen first.')
        checked = check_connection(adb, serial, operation)
        result = boot_meta(adb, serial, checked['usb_location'], report=report)
    else:
        refusal = platform_refusal(profile)
        if refusal:
            raise ValueError(refusal)
        location = usb_device_location(device.get('usb_location'))
        if not location:
            raise ValueError(UNKNOWN_PORT_WINDOWS if platform_support.IS_WINDOWS else UNKNOWN_PORT)
        restarter = restarter or restart.AutoRestart()
        if restarter.applies(device, adb):
            result = _boot_with_auto_restart(ctx, device, profile, adb, location, report, restarter)
        else:
            ctx.log({'msg': _manual_restart_text(profile), 'level': 'warn'})
            # the screens show the restart hint and count down to the deadline
            ctx.awaiting_restart(True, deadline=time.time() + META_WINDOW)
            try:
                result = boot_meta_from_preloader(serial, location, timeout=META_WINDOW, report=report,
                                                  profile=profile, cancelled=lambda: ctx.cancelled)
            except WaitCancelled:
                raise JobCancelled() from None     # Cancel while waiting: nothing was sent to the phone
            finally:
                ctx.awaiting_restart(False)
    return {'port': result['port'], 'usb_location': usb_device_location(result['usb_location'])}


def _manual_restart_text(profile):
    return f'Restart the phone now. {profile.label} enters service mode only while it starts.'


def _boot_with_auto_restart(ctx, device, profile, adb, location, report, restarter):
    """Watches for the preloader and, once the watch has started, restarts the phone from a helper thread.

    The helper waits for the screen to be unlocked (at most UNLOCK_TIMEOUT, within the watch), then
    restarts the phone; a Power restart meanwhile is caught by the watch. The restart goes only to the
    selected serial and never after a cancel, once the preloader was seen or after the watch ended. If
    the phone does not restart, the manual prompt is shown for the rest of the watch.
    """
    serial = device['serial']
    lock = threading.Lock()
    stop = threading.Event()   # set once the preloader is seen and when the watch ends
    state = {'seen': False, 'waiting': False}
    helpers = []

    def may_reboot():
        with lock:
            return not (ctx.cancelled or stop.is_set() or state['seen'])

    def gone():
        with lock:
            if state['seen']:
                return True
        return restarter.adb_gone(adb, serial)

    def restart_phone(ends, deadline):
        left = ends - time.monotonic()
        if restarter.wait_unlocked(ctx, adb, serial, restart.unlock_time(left), stop=stop, deadline=deadline) \
                and restarter.restart(ctx, device, adb, gone=gone, confirm_timeout=restart.CONFIRM_TIMEOUT,
                                      may_reboot=may_reboot, stop=stop):
            return
        with lock:
            if ctx.cancelled or stop.is_set() or state['seen']:
                return
            state['waiting'] = True
            ctx.log({'msg': _manual_restart_text(profile), 'level': 'warn'})
            ctx.awaiting_restart(True, deadline=deadline)

    def watched(event):
        if event.get('state') == 'waiting_for_restart':
            if not helpers:  # the watch has started: a Power restart is caught from now on
                ends = time.monotonic() + META_WINDOW
                thread = threading.Thread(target=restart_phone, args=(ends, time.time() + META_WINDOW),
                                          name='meta-auto-restart', daemon=True)
                helpers.append(thread)
                thread.start()
        else:
            with lock:  # the preloader (or META) answered: never prompt or restart from here on
                state['seen'] = True
                stop.set()
                if state['waiting']:
                    state['waiting'] = False
                    ctx.awaiting_restart(False)
        report(event)

    try:
        return boot_meta_from_preloader(serial, location, timeout=META_WINDOW, report=watched, profile=profile,
                                        cancelled=lambda: ctx.cancelled)
    except WaitCancelled:
        raise JobCancelled() from None         # Cancel while waiting: nothing was sent to the phone
    finally:
        stop.set()
        for thread in helpers:
            thread.join(timeout=restart.ADB_TIMEOUT + 2)
        with lock:
            if state['waiting']:
                state['waiting'] = False
                ctx.awaiting_restart(False)


def leave_meta(ctx, port, device, profile, adb, expected_after=None):
    """Restarts the phone from META into normal mode.

    'normal_confirmed' is False for firmware without ADB: only the META port going away is seen.
    """
    result = return_normal(adb, port, device['serial'], expected_after=expected_after,
                           report=_reporter(ctx), profile=profile)
    if not profile.adb:
        ctx.log({'msg': f'The phone left service mode. Normal start-up of {profile.label} cannot be '
                        'confirmed from this PC; check the phone screen.', 'level': 'warn'})
    return {**result, 'normal_confirmed': bool(profile.adb)}
