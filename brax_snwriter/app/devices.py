"""Polls for connected phones and describes them for the UI.

Polling only enumerates: ADB queries, serial-port listing and sysfs (on Windows, the PnP location
paths of an ADB phone). It never opens a serial
port or starts a META session, so it cannot disturb a running job or a phone in service mode.
"""
import re
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from serial.tools.list_ports import comports

from brax_snwriter import platform_support, profiles
from brax_snwriter.app.api import ApiError
from brax_snwriter.app.bus import activity_event
from brax_snwriter.discovery import adb_states

VENDOR = 0x0e8d
PID_ANDROID, PID_ANDROID_UT, PID_META, PID_BROM, PID_PRELOADER = 0x201c, 0x201d, 0x200e, 0x0003, 0x2000
CHIP = 'MT6835'
ADB_TIMEOUT = 10
WINDOWS_LOCATION_RETRY = 30   # seconds before a failed Windows USB location lookup is tried again
_IODE_FINGERPRINT = re.compile(r'BraX/lineage_brax3/brax3:\d+/[^/:]+/[^/:]+:user/release-keys')
_IODE_DISPLAY = re.compile(r'iode[-_ ]?v?(\d+(?:\.\d+)*)', re.I)
_LINEAGE_VERSION = re.compile(r'\d+(?:\.\d+)*')
_PROP_LINE = re.compile(r'^\[([^\]]+)\]: \[(.*)\]$')
_NOT_IDENTIFIED_PORT = 'The OS is identified when an operation connects to the phone.'
_UNIDENTIFIED = ('The OS is not identified without USB debugging. '
                 'Ubuntu Touch is identified when the phone enters Service mode.')

BATTERY_GAUGE = '/sys/class/power_supply/battery/capacity'


@dataclass
class DeviceSnapshot:
    serial: Optional[str] = None
    mode: str = 'normal'
    mode_detail: str = 'ADB'
    model: Optional[str] = None
    os_family: str = 'unknown'
    os_label: str = ''
    fingerprint: Optional[str] = None
    profile: Optional[str] = None
    supported: bool = False
    unsupported_reason: Optional[str] = None
    bootloader: str = 'unknown'
    battery: Optional[int] = None
    usb_location: Optional[str] = None
    port: Optional[str] = None
    chip: Optional[str] = None


def classify(props):
    """(os_family, os_label, supported, reason) from a phone's build properties."""
    fingerprint = props.get('ro.build.fingerprint') or ''
    display = props.get('ro.build.display.id') or ''
    if profiles.BASEOS.matches(fingerprint):
        return 'baseos', profiles.BASEOS.label, False, 'BaseOS is not supported in this beta'
    if profiles.UBUNTU_TOUCH.matches(fingerprint):
        return 'ubuntu-touch', 'Ubuntu Touch', True, None
    version = _LINEAGE_VERSION.match(props.get('ro.lineage.version') or '')
    version = version.group(0) if version else None
    if not version:
        match = _IODE_DISPLAY.search(display)
        version = match.group(1) if match else None
    if _IODE_FINGERPRINT.fullmatch(fingerprint) or 'iode' in display.lower():
        label = f'iodéOS {version}' if version else 'iodéOS'
        # Supported only when the build matches the iodéOS firmware profile (fail closed).
        if profiles.IODEOS.matches(fingerprint):
            return 'iodeos', label, True, None
        return 'iodeos', label, False, 'This iodéOS build is not recognised'
    return 'unknown', '', False, 'This OS build is not recognised'


def _profile_name(fingerprint):
    try:
        return profiles.by_fingerprint(fingerprint).name
    except ValueError:
        return None


def _parse_props(output):
    props = {}
    for line in output.splitlines():
        match = _PROP_LINE.match(line.strip())
        if match:
            props[match.group(1)] = match.group(2)
    return props


def _bootloader(props):
    return {'1': 'locked', '0': 'unlocked'}.get(props.get('ro.boot.flash.locked'), 'unknown')


class DeviceMonitor:
    def __init__(self, bus, adb_path_fn, interval=2.0, runner=subprocess.run, ports=comports,
                 usb_root=None, location_fn=platform_support.linux_usb_location, windows_location_fn=None):
        self._bus = bus
        self._adb_path_fn = adb_path_fn
        self._interval = interval
        self._run = runner
        self._ports = ports
        # Non-serial USB devices are listed from sysfs on Linux only; on Windows ADB covers them.
        self._usb_root = usb_root if usb_root is not None else \
            (None if platform_support.IS_WINDOWS else platform_support.SYSFS_USB)
        self._location_fn = location_fn
        # Windows has no sysfs: the location comes from the PnP location paths (one PowerShell call),
        # so it is looked up once per phone and kept while ADB lists it. Ubuntu Touch identity needs it
        # to catch the preloader on the same physical port.
        if windows_location_fn is None and platform_support.IS_WINDOWS and self._usb_root is None:
            windows_location_fn = platform_support.windows_usb_location
        self._windows_location_fn = windows_location_fn
        self._windows_locations = {}   # serial -> (location or None, time.monotonic() of the lookup)
        self._lock = threading.Lock()
        self._devices = []
        self._selected = None
        self._adb_error = None  # why ADB could not list phones, or None
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    # lifecycle
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='device-monitor', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=ADB_TIMEOUT + 2)
        self._thread = None

    def pause(self):
        self._paused.set()

    def resume(self):
        self._paused.clear()

    def _loop(self):
        while not self._stop.is_set():
            if not self._paused.is_set():
                try:
                    self.snapshot()
                except Exception as exc:  # the poll loop must never die
                    self._bus.emit(activity_event(f'Device scan failed: {exc}', 'warn'))
            self._stop.wait(self._interval)

    # state
    def devices(self):
        with self._lock:
            return [asdict(d) for d in self._devices]

    def selected(self):
        with self._lock:
            return self._pick()

    def adb_error(self):
        """Why the last poll could not list phones through ADB (not found, or failed), or None."""
        with self._lock:
            return self._adb_error

    def _pick(self):
        for device in self._devices:
            if self._key(device) == self._selected:
                return device
        return self._devices[0] if self._devices else None

    @staticmethod
    def _key(device):
        return device.serial or device.port

    def select(self, serial):
        with self._lock:
            if not any(d.serial == serial for d in self._devices):
                raise ApiError('unknown_device', f'No device {serial}')
            self._selected = serial
            event = self._event()
        self._bus.emit(event)

    def _event(self):
        picked = self._pick()
        return {'type': 'devices', 'devices': [asdict(d) for d in self._devices],
                'selected': self._key(picked) if picked else None, 'adb_error': self._adb_error}

    # one poll
    def snapshot(self):
        found, adb_error = self._scan()
        with self._lock:
            old = [asdict(d) for d in self._devices]
            old_selected = self._key(self._pick()) if self._devices else None
            old_error, self._adb_error = self._adb_error, adb_error
            self._devices = found
            if not any(self._key(d) == self._selected for d in found):
                self._selected = self._key(found[0]) if found else None
            changed = old != [asdict(d) for d in found] or old_selected != self._selected or old_error != adb_error
            event = self._event() if changed else None
        if adb_error != old_error:
            # Reported once when the error appears or changes, not on every poll.
            self._bus.emit(activity_event(adb_error, 'warn') if adb_error
                           else activity_event('ADB is working again', 'ok'))
        if event:
            self._bus.emit(event)
        return list(found)

    def _scan(self):
        """(devices found, ADB error or None)."""
        found, seen = [], set()
        adb_found, adb_error = self._adb_devices()
        for device in adb_found:
            found.append(device)
            seen.add(device.serial)
        locations = {d.usb_location for d in found if d.usb_location}
        found.extend(self._port_devices())
        found.extend(d for d in self._usb_devices()
                     if d.serial not in seen and d.usb_location not in locations)
        return found, adb_error

    def _adb(self, adb, *args):
        result = self._run([adb, *args], capture_output=True, text=True, timeout=ADB_TIMEOUT,
                           creationflags=platform_support.NO_WINDOW)
        if result.returncode != 0:
            raise RuntimeError((result.stderr or 'adb failed').strip())
        return result.stdout

    def _adb_devices(self):
        """(phones listed by ADB, error message or None)."""
        adb = self._adb_path_fn()
        if not adb:
            return [], 'ADB was not found, so phones with USB debugging are not listed. Set its path in Settings.'
        try:
            states = adb_states(self._adb(adb, 'devices', '-l'))
        except Exception as exc:  # noqa: BLE001 - any ADB failure is shown, then polling goes on
            return [], f'ADB failed, so phones with USB debugging are not listed: {str(exc) or type(exc).__name__}'
        for gone in set(self._windows_locations) - set(states):
            del self._windows_locations[gone]   # unplugged: it may come back on another port
        return [self._adb_device(adb, serial, state) for serial, state in states.items()], None

    def _adb_device(self, adb, serial, state):
        snap = DeviceSnapshot(serial=serial, mode='unresponsive', usb_location=self._location(serial),
                              unsupported_reason='The phone is not responding. Unplug it and plug it in again.')
        if state == 'unauthorized':
            snap.mode = 'unauthorized'
            snap.unsupported_reason = 'The phone has not allowed USB debugging for this PC yet.'
        elif state in ('recovery', 'sideload'):
            snap.mode = 'recovery'
            snap.unsupported_reason = 'The phone is in recovery mode. Boot Android to see its OS.'
        elif state == 'device':
            try:
                props = _parse_props(self._adb(adb, '-s', serial, 'shell', 'getprop'))
                snap.mode = 'recovery' if props.get('ro.bootmode') == 'recovery' else 'normal'
                family, label, supported, reason = classify(props)
                snap.fingerprint = props.get('ro.build.fingerprint') or None
                snap.model = props.get('ro.product.model') or None
                snap.os_family, snap.os_label, snap.supported, snap.unsupported_reason = \
                    family, label, supported, reason
                snap.profile = _profile_name(snap.fingerprint)
                snap.bootloader = _bootloader(props)
                snap.battery = self._battery(adb, serial)
            except Exception:
                snap.mode = 'unresponsive'
        return snap

    def _battery(self, adb, serial):
        """Battery percent: Android's battery service, or the kernel's gauge (Ubuntu Touch has no dumpsys)."""
        try:
            match = re.search(r'level:\s*(\d+)', self._adb(adb, '-s', serial, 'shell', 'dumpsys', 'battery'))
            if match:
                return int(match.group(1))
        except Exception:  # noqa: BLE001 - try the kernel gauge next
            pass
        try:
            text = self._adb(adb, '-s', serial, 'shell', 'cat', BATTERY_GAUGE).strip()
            return int(text) if re.fullmatch(r'\d{1,3}', text) and int(text) <= 100 else None
        except Exception:
            return None

    def _location(self, serial):
        if self._usb_root is None and self._windows_location_fn is not None:
            return self._windows_location(serial)
        if self._usb_root is None:
            return None
        try:
            return self._location_fn(serial, root=self._usb_root)
        except Exception:
            return None

    def _windows_location(self, serial):
        """The cached Windows USB location of an ADB phone; a failed lookup is retried after a while."""
        location, at = self._windows_locations.get(serial, (None, None))
        if location or (at is not None and time.monotonic() - at < WINDOWS_LOCATION_RETRY):
            return location
        try:
            location = self._windows_location_fn(serial) or None
        except Exception:  # noqa: BLE001 - an unknown location only disables what needs it
            location = None
        self._windows_locations[serial] = (location, time.monotonic())
        return location

    def _port_devices(self):
        found = []
        try:
            ports = list(self._ports())
        except Exception:
            return found
        for port in ports:
            if getattr(port, 'vid', None) != VENDOR:
                continue
            base = dict(port=port.device, usb_location=getattr(port, 'location', None),
                        unsupported_reason=_NOT_IDENTIFIED_PORT)
            if port.pid == PID_META:
                found.append(DeviceSnapshot(serial=getattr(port, 'serial_number', None) or None,
                                            mode='meta', mode_detail='META', **base))
            elif port.pid in (PID_BROM, PID_PRELOADER):
                detail = 'BROM' if port.pid == PID_BROM else 'Preloader'
                found.append(DeviceSnapshot(mode='flash', mode_detail=detail, chip=CHIP, **base))
        return found

    def _usb_devices(self):
        """Android-mode phones on the bus that ADB did not report (no ADB, no USB debugging)."""
        root = Path(self._usb_root) if self._usb_root else None
        if root is None or not root.is_dir():
            return []
        found = []
        for entry in root.iterdir():
            if ':' in entry.name:
                continue
            try:
                ids = [(entry / n).read_text(encoding='ascii', errors='replace').strip()
                       for n in ('idVendor', 'idProduct')]
            except OSError:
                continue
            if ids[0] == f'{VENDOR:04x}' and ids[1] in (f'{PID_ANDROID:04x}', f'{PID_ANDROID_UT:04x}'):
                try:
                    serial = (entry / 'serial').read_text(encoding='ascii', errors='replace').strip() or None
                except OSError:
                    serial = None
                found.append(DeviceSnapshot(serial=serial, usb_location=entry.name,
                                            unsupported_reason=_UNIDENTIFIED))
        return found
