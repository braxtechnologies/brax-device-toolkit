"""Entering and leaving META service mode from a job, shared by the identity services.

These wrap the engine's verified transitions (device_connection) and only report through the
job context; they never write a record.
"""
from contextlib import contextmanager

from brax_snwriter import platform_support, profiles
from brax_snwriter.app.jobs import JobCancelled, NothingWritten
from brax_snwriter.device_connection import boot_meta, boot_meta_from_preloader, return_normal
from brax_snwriter.discovery import check_connection
from brax_snwriter.platform_support import usb_device_location

# Without ADB (Ubuntu Touch) service mode is entered from the preloader on the phone's USB port.
# The device monitor learns that port from sysfs on Linux only, and the Windows path has not been
# tested on hardware, so this beta refuses it up front instead of failing after a restart.
WINDOWS_MANUAL_RESTART_REASON = ('Identity on {label} is not yet supported on Windows in this beta. '
                                 'Use the toolkit on Linux for this phone.')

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
    """Why this PC cannot run identity operations for the profile, or None."""
    if not profile.adb and platform_support.IS_WINDOWS:
        return WINDOWS_MANUAL_RESTART_REASON.format(label=profile.label)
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
    except (NothingWritten, JobCancelled):
        raise
    except Exception as exc:  # noqa: BLE001 - every failure before a write is reported the same way
        raise nothing_written(exc) from exc


def enter_meta(ctx, device, profile, adb, operation='imei'):
    """Boots the phone into META and verifies its identity. Returns {'port', 'usb_location'}."""
    serial = device['serial']
    report = _reporter(ctx)
    if profile.adb:
        if not adb:
            raise ValueError('ADB was not found. Set it up on the PC Setup screen first.')
        checked = check_connection(adb, serial, operation)
        result = boot_meta(adb, serial, checked['usb_location'], report=report)
    else:
        refusal = platform_refusal(profile)
        if refusal:
            raise ValueError(refusal)
        location = usb_device_location(device.get('usb_location'))
        if not location:
            raise ValueError('The USB port of this phone is not known. Unplug it, plug it in again and retry.')
        ctx.log({'msg': f'Restart the phone now. {profile.label} enters service mode only while it starts.',
                 'level': 'warn'})
        ctx.awaiting_restart(True)  # the screens show the restart hint and countdown from this flag
        try:
            result = boot_meta_from_preloader(serial, location, report=report, profile=profile)
        finally:
            ctx.awaiting_restart(False)
    return {'port': result['port'], 'usb_location': usb_device_location(result['usb_location'])}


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
