"""Simulated services for --mock runs and tests. Matches the preview device in web/js/mock.js.

BX_MOCK picks what is connected: unset or 'normal' (iodéOS and Ubuntu Touch phones), 'none',
'chip' (a powered-off phone seen only by its chip), 'unauthorized', 'baseos' (unsupported OS),
'recovery' (normal phones and a simulated recovery lock left by an unfinished identity write) or
'ubuntu' (only the Ubuntu Touch phone, so its factory partitions backup is allowed).

The simulated Ubuntu Touch phone has developer mode (ADB) on, so it restarts by itself as the real
app does (services/restart): the job waits briefly for its screen to be unlocked, then restarts it.
Only a restart right after leaving service mode is by hand, as the phone is not back on ADB yet.
"""
import hashlib
import os
import time
from dataclasses import asdict
from pathlib import Path
from datetime import datetime, timezone

from brax_snwriter import profiles, spflash_dump
from brax_snwriter.app.api import ApiError, Services
from brax_snwriter.app.bus import activity_event
from brax_snwriter.app.devices import DeviceSnapshot
from brax_snwriter.app.jobs import JobBusy, JobCancelled, JobRunner
from brax_snwriter.app.services import dump as dump_jobs
from brax_snwriter.app.services import install as install_jobs
from brax_snwriter.app.services import pcsetup as pcsetup_jobs
from brax_snwriter.app.services import update as update_jobs
from brax_snwriter.app.services import support as support_jobs
from brax_snwriter.app.services import fulldata as full_jobs
from brax_snwriter.app.services import userdata as data_jobs
from brax_snwriter.app.services.support import SupportService
from brax_snwriter.app.services.userdata import DataService
from brax_snwriter.app.services import identity as identity_jobs
from brax_snwriter.app.services.dump import (CHECK_MATCHED, CHECK_SINGLE, CONNECT_TIMEOUT, DUMP_STEPS,
                                             ONLY_THIS_PHONE, DumpService)
from brax_snwriter.app.services.identity import VERIFY_STEPS, WRITE_STEPS, IdentityService, check_write
from brax_snwriter.app.services.meta import META_WINDOW, nothing_written
from brax_snwriter.app.services.records import (ADB_BACKUP_STEPS, BACKUP_STEPS, RESTORE_STEPS, build_plan,
                                                check_confirmed, identity_support, snapshot_summary,
                                                snapshot_values)
from brax_snwriter.app.services.restart import RESTARTING, UNLOCK_MESSAGE
from brax_snwriter.imei import encode_record

MOCK_DEVICE = {
    'serial': 'BX3TEST000000001',
    'mode': 'normal',
    'mode_detail': 'ADB',
    'model': 'BraX3',
    'os_family': 'iodeos',
    'os_label': 'iodéOS 7.10',
    'fingerprint': profiles.IODEOS.fingerprint,
    'profile': 'iodeos',
    'supported': True,
    'unsupported_reason': None,
    'bootloader': 'locked',
    'battery': 82,
    'usb_location': None,
    'port': None,
    'chip': None,
}
MOCK_UT_DEVICE = dict(MOCK_DEVICE, serial='BX3TEST000000002', os_family='ubuntu-touch', os_label='Ubuntu Touch',
                      fingerprint=profiles.UBUNTU_TOUCH.fingerprint, profile='ubuntu-touch', battery=64,
                      usb_location='1-2')
MOCK_CHIP_DEVICE = dict(MOCK_DEVICE, serial=None, mode='flash', mode_detail='BROM', model=None, os_family='unknown',
                        os_label='', fingerprint=None, profile=None, supported=False,
                        unsupported_reason='The OS is identified when an operation connects to the phone.',
                        bootloader='unknown', battery=None, usb_location='1-2', port='/dev/ttyACM0', chip='MT6835')
MOCK_UNAUTHORIZED_DEVICE = dict(MOCK_DEVICE, mode='unauthorized', model=None, os_family='unknown', os_label='',
                                fingerprint=None, profile=None, supported=False,
                                unsupported_reason='The phone has not allowed USB debugging for this PC yet.',
                                bootloader='unknown', battery=None)
MOCK_BASEOS_DEVICE = dict(MOCK_DEVICE, os_family='baseos', os_label=profiles.BASEOS.label,
                          fingerprint=profiles.BASEOS.fingerprint, profile=None, supported=False,
                          unsupported_reason='BaseOS is not supported in this beta')
SCENARIOS = {
    'normal': (MOCK_DEVICE, MOCK_UT_DEVICE),
    'none': (),
    'chip': (MOCK_CHIP_DEVICE,),
    'unauthorized': (MOCK_UNAUTHORIZED_DEVICE,),
    'baseos': (MOCK_BASEOS_DEVICE,),
    'recovery': (MOCK_DEVICE, MOCK_UT_DEVICE),
    'ubuntu': (MOCK_UT_DEVICE,),
}
MOCK_RECOVERY = {'job_id': 'mock00000001', 'kind': 'identity.write', 'started': '2026-12-03T09:41:52+00:00',
                 'record_dir': None}
MOCK_WIFI_MAC, MOCK_BT_MAC = 'D8:3E:EF:00:00:23', 'D8:3E:EF:00:00:B3'
# Factory partition sizes from the iodéOS 7.10 scatter (hardware-facts).
MOCK_PARTITION_SIZES = {'proinfo': 0x300000, 'nvcfg': 0x2000000, 'nvdata': 0x4000000, 'nvram': 0x4000000,
                        'protect1': 0x800000, 'protect2': 0x800000, 'persist': 0x32f8000}
MOCK_SPFLASH_TOOL = '~/Programs/SP_Flash_Tool_v6.2228/SPFlashToolV6.sh'
JOB_KINDS = ('read_info', 'write_identity', 'restore', 'flash')
STEP_SECONDS = 0.3


class MockMonitor:
    def __init__(self, bus, devices=(MOCK_DEVICE, MOCK_UT_DEVICE)):
        self._bus = bus
        self._devices = [dict(d) for d in devices]
        self._selected = self._devices[0]['serial'] if self._devices else None
        bus.emit(activity_event('Running with simulated devices - no phone is connected'))
        if self._devices and self._devices[0]['supported']:
            bus.emit(activity_event('Read device info: BraX3 - iodéOS 7.10 - bootloader locked - battery 82%'))

    def devices(self):
        return [dict(d) for d in self._devices]

    def selected(self):
        chosen = next((d for d in self._devices if d['serial'] == self._selected), None)
        return DeviceSnapshot(**chosen) if chosen else None

    def pause(self):
        pass

    def resume(self):
        pass

    @staticmethod
    def adb_error():
        return None

    def select(self, serial):
        if not any(d['serial'] == serial for d in self._devices):
            raise ApiError('unknown_device', f'No device {serial}')
        self._selected = serial
        self._bus.emit({'type': 'devices', 'devices': self.devices(), 'selected': serial})


class MockJobRunner(JobRunner):
    """A JobRunner with a simulated recovery lock that lives in memory, never in the data root."""

    def __init__(self, bus, data_root, marker):
        super().__init__(bus, data_root)
        self._simulated = dict(marker)

    def start(self, kind, fn, *, mutating, record_dir=None):
        if mutating and self._simulated:
            raise ApiError('recovery_required',
                           'A previous write did not finish; resolve it on the Recovery screen first')
        return super().start(kind, fn, mutating=mutating, record_dir=record_dir)

    def recovery(self):
        return dict(self._simulated) if self._simulated else super().recovery()

    def clear_recovery(self, note):
        if not self._simulated:
            return super().clear_recovery(note)
        with self._lock:
            if self._job and self._job['state'] == 'running':
                raise JobBusy('Cannot clear recovery while a job is running')
            self._simulated = None
            self._activity(None, f'Recovery cleared: {note}' if note else 'Recovery cleared', 'warn')


def _fake_job(step_seconds):
    def run(ctx, params):
        for step in range(1, 5):
            ctx.step(f'Step {step} of 4')
            time.sleep(step_seconds)
            if ctx.cancelled:
                raise JobCancelled()
            ctx.progress(step, 4)
        return {}
    return run


def _snapshot(serial, first, second):
    imeis = {str(i): (b'\xff' * 10).hex() for i in range(1, 11)}
    imeis['1'], imeis['2'] = encode_record(first).hex(), encode_record(second).hex()
    return {'serial': serial, 'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'profile': 'ubuntu-touch',
            'imeis': imeis}


def _adb_snapshot(serial):
    return {'serial': serial, 'fingerprint': profiles.IODEOS.fingerprint, 'profile': 'iodeos', 'source': 'adb',
            'values': {'imei1': '490154203237518', 'imei2': '356938035643809', 'bt_mac': MOCK_BT_MAC}}


class MockRecords:
    """In-memory identity backups; plans use the real rules."""

    def __init__(self):
        self._dumps = []  # rows of simulated factory partitions, device image and My data backups
        self._records = {
            '20261130T180200Z-mock00000001': ('2026-11-30T18:02:00+00:00',
                                              _snapshot('BX3TEST000000002', '490154203237518', '356938035643809')),
            '20261102T211200Z-mock00000002': ('2026-11-02T21:12:00+00:00',
                                              _snapshot('BX3TEST000000009', '352099001761481', '358240051111110')),
        }

    @staticmethod
    def support(device):
        return identity_support(device)

    def list(self):
        rows = [{'id': rid, 'kind': 'identity', 'serial': snap['serial'], 'created': created, 'verified': True,
                 'path': f'~/BraxDeviceToolkit/snapshots/{rid}', 'values': snapshot_summary(snap)}
                for rid, (created, snap) in self._records.items()]
        rows += [dict(r) for r in self._dumps]
        for row in rows:    # simulated phones: serial …1 runs iodéOS, the others Ubuntu Touch
            family = 'iodeos' if str(row['serial']).endswith('1') else 'ubuntu-touch'
            row.setdefault('os', family)
            row.setdefault('os_label', {'iodeos': 'iodéOS 7.10', 'ubuntu-touch': 'Ubuntu Touch'}[family])
        return sorted(rows, key=lambda r: r['created'], reverse=True)

    def latest_identity(self, serial):
        return next((r for r in self.list() if r['kind'] == 'identity' and r['serial'] == serial), None)

    def add_record(self, kind, folder, serial, values):
        """Adds a simulated dump, image or data backup row; its record id."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        rid = now.strftime('%Y%m%dT%H%M%SZ') + f'-mock{kind}' + datetime.now(timezone.utc).strftime('%S%f')[:4]
        self._dumps.append({'id': rid, 'kind': kind, 'serial': serial, 'created': now.isoformat(),
                            'verified': True, 'path': f'~/BraxDeviceToolkit/{folder}/{rid}', 'values': values})
        return rid

    def add_dump(self, serial, macs):
        rid = self.add_record('dump', 'dumps', serial, {
            'Wi-Fi MAC': macs['wifi_mac'], 'Bluetooth MAC': macs['bt_mac'],
            'Partitions': str(len(MOCK_PARTITION_SIZES))})
        return rid

    def snapshot(self, record_id):
        """The simulated snapshot of a backup."""
        return self._records[record_id][1]

    def identity_values(self, record_id):
        return snapshot_values(self._records[record_id][1])

    def restore_plan(self, record_id, device, include_identity):
        if record_id not in self._records:
            raise ValueError(f'No identity backup {record_id}')
        return build_plan(record_id, self._records[record_id][1], device, include_identity)

    def add(self, serial, method='meta'):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        rid = now.strftime('%Y%m%dT%H%M%SZ') + '-mock' + now.strftime('%H%M%S%f')[:8]
        snap = _adb_snapshot(serial) if method == 'adb' else _snapshot(serial, '490154203237518', '356938035643809')
        self._records[rid] = (now.isoformat(), snap)
        return rid


def _deadline(window):
    """The simulated end of the wait for the phone (epoch seconds), as the real jobs send it."""
    return time.time() + window


def _auto_restart(ctx, step_seconds, window=META_WINDOW):
    """A simulated automatic restart of the Ubuntu Touch phone: a short wait for the unlock, then the restart."""
    ctx.log({'msg': f'{UNLOCK_MESSAGE} (simulated)', 'level': 'warn'})
    ctx.awaiting_unlock(True, deadline=_deadline(window))
    try:
        time.sleep(step_seconds)
        if ctx.cancelled:
            raise JobCancelled()
    finally:
        ctx.awaiting_unlock(False)
    ctx.restart_requested()
    ctx.log({'msg': f'{RESTARTING} (simulated)'})


def _steps(ctx, steps, step_seconds, restart_at=(), auto_at=()):
    """Runs simulated steps. At the steps in auto_at the phone restarts by itself (after an unlock); at
    the steps in restart_at the job waits for a (simulated) manual restart."""
    for i, step in enumerate(steps, 1):
        ctx.step(step)
        if step in auto_at:
            _auto_restart(ctx, step_seconds)
        if step in restart_at:
            ctx.log({'msg': 'Restart the phone now (simulated)', 'level': 'warn'})
            ctx.awaiting_restart(True, deadline=_deadline(META_WINDOW))
        time.sleep(step_seconds)
        if step in restart_at:
            ctx.awaiting_restart(False)
        ctx.progress(i, len(steps))


def _records_jobs(records, monitor, step_seconds):
    def backup(ctx, params):
        device = asdict(monitor.selected())
        support = identity_support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        if support['method'] == 'adb':  # iodéOS: read over ADB, no restart
            _steps(ctx, ADB_BACKUP_STEPS, step_seconds)
            if ctx.cancelled:
                raise JobCancelled()
            ctx.log({'msg': 'Identity read over ADB: IMEI SIM 1 …7518, SIM 2 …3809, '
                            'Bluetooth MAC …:B3 (simulated)'})
            rid = records.add(device['serial'], 'adb')
            return {'record_id': rid, 'serial': device['serial'], 'method': 'adb', 'normal_confirmed': True,
                    'values': snapshot_summary(records.snapshot(rid))}
        auto_at = BACKUP_STEPS[:1] if support['restart_needed'] else ()
        _steps(ctx, BACKUP_STEPS, step_seconds, auto_at=auto_at)
        if ctx.cancelled:
            raise JobCancelled()
        return {'record_id': records.add(device['serial']), 'method': 'meta', 'normal_confirmed': False}

    def restore(ctx, params):
        check_confirmed(params)
        device = asdict(monitor.selected())
        try:
            plan = records.restore_plan(params.get('record_id'), device, bool(params.get('include_identity')))
        except ValueError as exc:
            raise nothing_written(exc) from exc
        if plan['needs_legal_ack'] and params.get('legal_ack') is not True:
            raise nothing_written('Copying identity from another phone needs the legal acknowledgment')
        if not plan['restore']:
            raise nothing_written('Nothing to restore: every value in this backup is left out for this phone')
        # Ubuntu Touch restarts by itself to enter service mode; for the check after the write it has just
        # left service mode and is not back on ADB yet, so it is restarted by hand.
        needed = identity_support(device)['restart_needed']
        _steps(ctx, RESTORE_STEPS, step_seconds, restart_at=RESTORE_STEPS[2:3] if needed else (),
               auto_at=RESTORE_STEPS[:1] if needed else ())
        return {'restored': [i['value'] for i in plan['restore']], 'written': True, 'verified': True,
                'initialized_blank': [], 'normal_confirmed': False,
                'message': 'IMEIs restored and verified after a restart (simulated).'}

    return {'records.backup': (backup, False), 'records.restore': (restore, True)}


class MockDump(DumpService):
    """A simulated factory partitions or device image backup: the real support rules, scripted steps, fake MACs."""

    def __init__(self, data_root, records, step_seconds):
        super().__init__(data_root, adb_path=lambda: 'adb', spflash_path=self._mock_tool)
        self._data_root = data_root
        self._records = records
        self._step_seconds = step_seconds

    def _mock_tool(self):
        from brax_snwriter.app import settings
        return settings.load(self._data_root)['spflash'] or MOCK_SPFLASH_TOOL

    def inspect_package(self, path=None):
        if path is None or (isinstance(path, str) and not path.strip()):
            return {'path': None, 'builtin': True, 'package_name': spflash_dump.BUILTIN_NAME, 'os_hint': None,
                    'verified': True, 'package_verified': True, 'warning': None,
                    'partitions': dict(MOCK_PARTITION_SIZES), 'image_partitions': _mock_image_sizes(),
                    'flash_xml': None, 'scatter': None}
        if not isinstance(path, str):
            raise ValueError('The SP Flash package path is not valid.')
        name = path.strip().replace('\\', '/').rsplit('/', 1)[-1]
        name = name[:-4] if name.lower().endswith('.zip') else name
        return {'path': path.strip(), 'builtin': False, 'package_name': name,
                'os_hint': spflash_dump._os_hint(name), 'verified': None, 'package_verified': False,
                'warning': 'This package has no checksum file next to it, so it is not verified (simulated).',
                'partitions': dict(MOCK_PARTITION_SIZES), 'image_partitions': _mock_image_sizes(),
                'flash_xml': None, 'scatter': None}

    def _pause(self, ctx, seconds=None):
        time.sleep(self._step_seconds if seconds is None else seconds)
        if ctx.cancelled:
            raise JobCancelled()

    def run_rescue(self, ctx, connected=None):
        return _mock_rescue(self, ctx, connected)

    def run(self, ctx, device, package_path=None, connected=None, mode=dump_jobs.FACTORY):
        support = self.support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        ctx.step(DUMP_STEPS[0])
        if support['restart_needed'] and (connected is None or len(connected) != 1):
            raise ValueError(ONLY_THIS_PHONE)
        package = self.inspect_package(package_path)
        if package['warning']:
            ctx.log({'msg': package['warning'], 'level': 'warn'})
        self._pause(ctx)
        # Nothing is written in the simulation; the folder is only named, for the failed/cancelled job event.
        ctx.record_dir = (Path(self._data_root) / mode.folder /
                          datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-mockdump'))
        ctx.step(DUMP_STEPS[1])
        if support['restart_needed']:  # Ubuntu Touch with ADB: restarts by itself once unlocked
            _auto_restart(ctx, self._step_seconds, window=CONNECT_TIMEOUT)
        else:
            ctx.restart_requested()
            ctx.log({'msg': 'Restarting the phone into download mode (simulated)'})
        self._pause(ctx)
        ctx.step(DUMP_STEPS[2])
        sizes = package[mode.sizes_key]
        names = list(sizes)
        for index, name in enumerate(names, 1):
            self._pause(ctx, self._step_seconds / (2 if mode is dump_jobs.FACTORY else 12))
            if mode is dump_jobs.FACTORY:
                ctx.log({'msg': f'Read {name} ({index} of {len(names)})'})
            ctx.progress(round(100 * index / len(names)), 100, log=False)
        ctx.step(DUMP_STEPS[3])
        self._pause(ctx)
        macs = {'wifi_mac': MOCK_WIFI_MAC, 'bt_mac': MOCK_BT_MAC}
        check = CHECK_SINGLE if support['restart_needed'] else CHECK_MATCHED
        if check == CHECK_MATCHED:
            ctx.log({'msg': 'The dump matches the selected phone (Bluetooth MAC …:B3) (simulated)', 'level': 'ok'})
        ctx.log({'msg': 'Factory MACs: Wi-Fi …:23, Bluetooth …:B3 (simulated)'})
        if mode is dump_jobs.FACTORY:
            record_id = self._records.add_dump(device['serial'], macs)
        else:
            record_id = self._records.add_record('image', mode.folder, device['serial'], {
                'Partitions': str(len(sizes)), 'Size': f'{sum(sizes.values()) / 2**30:.1f} GiB'})
        ctx.step(DUMP_STEPS[4])
        self._pause(ctx)
        fake_sha = hashlib.sha256(record_id.encode()).hexdigest()
        return {'record_id': record_id, 'path': f'~/BraxDeviceToolkit/{mode.folder}/{record_id}',
                'partitions': {n: {'size': s, 'sha256': fake_sha} for n, s in sizes.items()},
                'macs': macs, 'package_verified': package['package_verified'],
                'normal_confirmed': None if support['restart_needed'] else True, 'identity_check': check}


def _mock_rescue(service, ctx, connected):
    """The simulated Rescue readback: the real refusals, scripted steps, the phone of the first mock backup."""
    ctx.step(dump_jobs.RESCUE_STEPS[0])
    if connected is not None and len(connected) > 1:
        raise ValueError(dump_jobs.RESCUE_ONE_PHONE)
    service._pause(ctx)
    ctx.step(dump_jobs.RESCUE_STEPS[1])
    ctx.restart_requested()
    ctx.log({'msg': dump_jobs.MANUAL_RESTART, 'level': 'warn'})
    ctx.awaiting_restart(True, deadline=time.time() + CONNECT_TIMEOUT)
    service._pause(ctx, service._step_seconds * 2)
    ctx.awaiting_restart(False)
    ctx.step(dump_jobs.RESCUE_STEPS[2])
    names = list(MOCK_PARTITION_SIZES)
    for index, name in enumerate(names, 1):
        service._pause(ctx, service._step_seconds / 2)
        ctx.log({'msg': f'Read {name} ({index} of {len(names)})'})
        ctx.progress(round(100 * index / len(names)), 100, log=False)
    ctx.step(dump_jobs.RESCUE_STEPS[3])
    service._pause(ctx)
    macs = {'wifi_mac': MOCK_WIFI_MAC, 'bt_mac': MOCK_BT_MAC}
    serial = MOCK_DEVICE['serial']
    record_id = service._records.add_dump(serial, macs)
    ctx.log({'msg': f'{dump_jobs.RESCUE_TITLE}: this is {serial}, the phone of an earlier backup (simulated)',
             'level': 'ok'})
    fake_sha = hashlib.sha256(record_id.encode()).hexdigest()
    return {'record_id': record_id, 'path': f'~/BraxDeviceToolkit/dumps/{record_id}', 'serial': serial,
            'known_phone': True, 'partitions': {n: {'size': z, 'sha256': fake_sha} for n, z in MOCK_PARTITION_SIZES.items()},
            'macs': macs, 'identity_check': CHECK_SINGLE}


def _mock_image_sizes():
    """The device image partitions of the files built into the app (their real names and sizes)."""
    return spflash_dump.image_partitions(spflash_dump.builtin_package()['partitions'])


class MockData(DataService):
    """A simulated My data backup: the real support rules, scripted steps and made-up counts."""

    def __init__(self, data_root, records, step_seconds):
        super().__init__(data_root, adb_path=lambda: 'adb', reachable=lambda adb, serial: True)
        self._data_root = data_root
        self._records = records
        self._step_seconds = step_seconds

    def restore_plan(self, device, record_id):
        record = next((r for r in self._records.list() if r['id'] == record_id and r['kind'] == 'data'), None)
        if record is None:
            raise ValueError('Choose a My data backup first.')
        support = self.support(device)
        reason = None if support['supported'] else support['reason']
        if reason is None and record['os'] != device.get('profile'):
            made = record['os_label'].split(' ')[0] if record['os'] == 'iodeos' else 'Ubuntu Touch'
            reason = (f'These files were backed up on {made}. Install {made} first, then restore them: the two '
                      'systems keep files in different places.')
        return {'record_id': record_id, 'files': int(record['values']['Files']), 'bytes': 3_420_000_000,
                'root': support['root'], 'folders': ['DCIM', 'Documents', 'Download'],
                'same_phone': record['serial'] == device.get('serial'), 'from_serial': record['serial'],
                'blocked': reason is not None, 'reason': reason,
                'rules': 'Files that are already on the phone are left as they are; nothing is overwritten or deleted.'}

    def restore(self, ctx, device, record_id):
        return _mock_data_restore(self, ctx, device, record_id)

    def run(self, ctx, device):
        support = self.support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        files, size, apps = 1284, 3_420_000_000, 23
        for index, step in enumerate(data_jobs.DATA_STEPS):
            ctx.step(step)
            for part in range(1, 5):
                time.sleep(self._step_seconds / 4)
                if ctx.cancelled:
                    raise JobCancelled()
                if index == 2:
                    ctx.progress(part * 25, 100, log=False)
        record_id = self._records.add_record('data', data_jobs.FOLDER, device['serial'], {
            'Files': str(files), 'Size': f'{size / 2**20:.1f} MiB', 'Apps listed': str(apps)})
        ctx.log({'msg': f'My data backup saved: {files} files (simulated)', 'level': 'ok'})
        return {'record_id': record_id, 'path': f'~/BraxDeviceToolkit/{data_jobs.FOLDER}/{record_id}',
                'files': files, 'bytes': size, 'apps': apps, 'folders': ['DCIM', 'Documents', 'Download']}


MOCK_WRONG_PASSCODE = '0000'  # the one passcode the simulated phone refuses


class MockFull(full_jobs.FullDataService):
    """A simulated full backup and restore: the real support and passcode rules, scripted steps."""

    def __init__(self, data_root, records, step_seconds):
        super().__init__(data_root, adb_path=lambda: 'adb', reachable=lambda adb, serial: True)
        self._records = records
        self._step_seconds = step_seconds

    def _steps(self, ctx, steps, busy):
        for index, step in enumerate(steps):
            ctx.step(step)
            for part in range(1, 5):
                time.sleep(self._step_seconds / 4)
                if ctx.cancelled:
                    raise JobCancelled()
                if index == busy:
                    ctx.progress(part * 25, 100, log=False)

    def run(self, ctx, device, passcode):
        support = self.support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        if full_jobs._passcode(passcode) == MOCK_WRONG_PASSCODE:
            raise full_jobs.NothingChanged(full_jobs.WRONG_PASSCODE)
        files, size = 48211, 7_840_000_000
        self._steps(ctx, full_jobs.STEPS, 1)
        record_id = self._records.add_record('full', full_jobs.FOLDER, device['serial'], {
            'Files': str(files), 'Size': f'{size / 2**30:.2f} GiB'})
        ctx.log({'msg': f'Full backup saved: {files} files (simulated)', 'level': 'ok'})
        return {'record_id': record_id, 'path': f'~/BraxDeviceToolkit/{full_jobs.FOLDER}/{record_id}', 'files': files,
                'bytes': size, 'folders': ['android-data', 'system-data', 'user-data'], 'changed_while_read': False}

    def restore_plan(self, device, record_id):
        record = next((r for r in self._records.list() if r['id'] == record_id and r['kind'] == 'full'), None)
        if record is None:
            raise ValueError('Choose a full backup first.')
        support = self.support(device)
        reason = None if support['supported'] else support['reason']
        if reason is None and record['serial'] != device.get('serial'):
            reason = (f'This full backup was made on {record["serial"]}. It holds that phone\'s system settings, so it '
                      'is restored only to that phone.')
        return {'record_id': record_id, 'bytes': 7_840_000_000, 'files': int(record['values']['Files']),
                'os_label': record.get('os_label'), 'from_serial': record['serial'],
                'same_phone': bool(device) and record['serial'] == device.get('serial'),
                'blocked': reason is not None, 'reason': reason, 'confirm_word': full_jobs.RESTORE_WORD,
                'rules': ('Apps, app data, settings and files of the backup replace those on the phone, then the '
                          'phone restarts. Afterwards its passcode is the one it had when the backup was made.')}

    def restore(self, ctx, device, record_id, passcode, typed):
        try:
            plan = self.restore_plan(device, record_id)
        except ValueError as exc:
            raise full_jobs.NothingChanged(str(exc)) from None
        if plan['blocked']:
            raise full_jobs.NothingChanged(plan['reason'])
        if typed != full_jobs.RESTORE_WORD:
            raise full_jobs.NothingChanged(f'Type {full_jobs.RESTORE_WORD} to confirm.')
        if full_jobs._passcode(passcode) == MOCK_WRONG_PASSCODE:
            raise full_jobs.NothingChanged(full_jobs.WRONG_PASSCODE)
        self._steps(ctx, full_jobs.RESTORE_STEPS, 2)
        ctx.log({'msg': 'Full restore: everything was written back (simulated)', 'level': 'ok'})
        return {'record_id': record_id, 'bytes': plan['bytes'], 'files': plan['files'], 'back': True,
                'note': ('The phone restarts with the apps, settings and files of the backup. Unlock it with the '
                         'passcode it had when the backup was made.')}


def _mock_data_restore(service, ctx, device, record_id):
    plan = service.restore_plan(device, record_id)
    if plan['blocked']:
        raise ValueError(plan['reason'])
    for index, step in enumerate(data_jobs.RESTORE_STEPS):
        ctx.step(step)
        for part in range(1, 5):
            time.sleep(service._step_seconds / 4)
            if ctx.cancelled:
                raise JobCancelled()
            if index == 2:
                ctx.progress(part * 25, 100, log=False)
    ctx.log({'msg': f'My data restore: {plan["files"]} files copied (simulated)', 'level': 'ok'})
    return {'record_id': record_id, 'copied': plan['files'], 'bytes': plan['bytes'], 'already_there': 0,
            'kept_different': [], 'root': plan['root']}


MOCK_CATALOG = (('iode-7.10-20261127-brax3-spflash.zip', 1597122934), ('iode-7.9-20261020-brax3-spflash.zip', 1599653711),
                ('ubuntutouchos-0.9.8-beta-20261130-brax3-spflash.zip', 2146632043))
MOCK_IMAGES = ('preloader', 'preloader_backup', 'vbmeta_a', 'md1img_a', 'lk_a', 'boot_a', 'vendor_boot_a', 'dtbo_a',
               'tee_a', 'logo_a', 'super', 'userdata')


def mock_patch_plan():
    """The identity plan of a simulated backup: the factory partitions at their real sizes, no files."""
    from unittest import mock as _mock

    def plan(folder, backup_folder, partitions):
        return {'images': [{'partition': n, 'size': MOCK_PARTITION_SIZES.get(n, 8 * 1024 * 1024)}
                           for n in spflash_dump.FACTORY_PARTITIONS]}
    return _mock.patch.object(install_jobs.spflash_install, 'identity_plan', side_effect=plan)


class MockInstall(install_jobs.InstallService):
    """A simulated Install OS: the real review rules and wording; no download, no tool, no phone write."""

    def __init__(self, data_root, dump, records, step_seconds):
        super().__init__(data_root, adb_path=lambda: 'adb', spflash_path=lambda: MOCK_SPFLASH_TOOL, dump=dump,
                         records=records)
        self._step_seconds = step_seconds
        self._downloaded = set()

    def catalog(self, refresh=False):
        rows = []
        for name, size in MOCK_CATALOG:
            rows.append({**install_jobs.describe(name), 'name': name, 'size': size, 'signed': True,
                         'path': f'~/BraxDeviceToolkit/packages/{name}' if name in self._downloaded else None})
        return install_jobs.latest(rows)

    def _wait(self, ctx, steps, parts=4):
        for step in steps:
            ctx.step(step)
            for part in range(1, parts + 1):
                time.sleep(self._step_seconds / parts)
                if ctx.cancelled:
                    raise JobCancelled()
                ctx.progress(part * 100 // parts, 100, log=False)

    def download(self, ctx, name):
        if name not in dict(MOCK_CATALOG):
            raise ValueError(f'{name} is not in the Brax catalog.')
        self._wait(ctx, ['Download'], parts=8)
        self._downloaded.add(name)
        return {'path': f'~/BraxDeviceToolkit/packages/{name}', 'name': name}

    def prepare(self, ctx, path, official=False):
        name = str(path or '').replace('\\', '/').rsplit('/', 1)[-1]
        info = install_jobs.describe(name)
        if info is None:
            raise ValueError('This file is not an iodéOS or Ubuntu Touch SP Flash package for the BraX3 '
                             '(…-brax3-spflash.zip). Other packages are not installed by this version.')
        self._wait(ctx, install_jobs.PREPARE_STEPS)
        images = [{'partition': n, 'file': n.removesuffix('_a') + '.img', 'path': f'/mock/{n}.img',
                   'size': 1_800_000_000 if n == 'super' else 8_000_000, 'partition_size': 0} for n in MOCK_IMAGES]
        prepared = {**info, 'path': str(path), 'name': name, 'size': dict(MOCK_CATALOG).get(name, 1_600_000_000),
                    'sha256': hashlib.sha256(name.encode()).hexdigest(), 'signature': True, 'trust': 'Verified by Brax',
                    'images': [{k: i[k] for k in ('partition', 'file', 'size')} for i in images], 'has_userdata': True}
        self._prepared[str(path)] = {'public': prepared, 'plan': {'images': images}, 'extracted': None,
                                     'official': bool(official)}
        return prepared

    def _slot_check(self, device, profile, add):
        add('pass', 'The phone starts from slot A, which the package installs')

    def _restore_entry(self, backup):
        """The simulated 'package' of a restore from a device image: no download, no files."""
        row = next((r for r in self._records.list() if r['kind'] == 'image' and r['id'] == backup), None)
        if row is None:
            raise ValueError('The device image backup was not found on this PC.')
        key = install_jobs.BACKUP_PATH + row['id']
        images = [{'partition': n, 'file': n.removesuffix('_a') + '.img', 'path': f'/mock/{n}.img',
                   'size': 1_800_000_000 if n == 'super' else 8_000_000, 'partition_size': 0} for n in MOCK_IMAGES]
        public = {'family': row.get('os'), 'os_label': install_jobs.FAMILIES.get(row.get('os'), 'iodéOS'), 'version': '',
                  'date': row['created'][:10], 'path': key, 'name': f'Device image of {row["created"][:10]}',
                  'size': 10_600_000_000, 'sha256': None, 'signature': True, 'trust': 'Your own backup',
                  'images': [{k: i[k] for k in ('partition', 'file', 'size')} for i in images], 'has_userdata': True,
                  'from_backup': True}
        self._prepared[key] = {'public': public, 'plan': {'images': images}, 'extracted': None, 'official': True,
                               'backup': row['id']}
        return key

    def _dump_backup(self, backup):
        """A simulated factory backup: the row, and a manifest made from it."""
        row = next((r for r in self._records.list() if r['kind'] == 'dump' and r['id'] == backup), None)
        if row is None:
            raise ValueError('The factory partitions backup was not found on this PC.')
        values = row.get('values') or {}
        return row, {'serial': row['serial'], 'macs': {'wifi_mac': values.get('Wi-Fi MAC'), 'bt_mac': values.get('Bluetooth MAC')}}

    def identity_review(self, device, connected, backup):
        """The real rules, without files: no partition table is assembled."""
        with mock_patch_plan():
            review = super().identity_review(device, connected, backup)
        return review

    def identity_run(self, ctx, device, connected, backup, typed):
        from brax_snwriter.app.jobs import NothingWritten
        ctx.step(install_jobs.IDENTITY_STEPS[0])
        try:
            review = self.identity_review(device, connected, backup)
            blocks = [c['text'] for c in review['checks'] if c['level'] == 'block']
            if blocks:
                raise ValueError(blocks[0])
            if typed != review['confirm_word']:
                raise ValueError(f'Type {review["confirm_word"]} to confirm the identity restore.')
        except ValueError as exc:
            raise NothingWritten(f'{exc} Nothing was written to the phone.') from None
        ctx.restart_requested()
        self._wait(ctx, install_jobs.IDENTITY_STEPS[1:3])
        ctx.step(install_jobs.IDENTITY_STEPS[3])
        time.sleep(self._step_seconds)
        return {'record_id': 'mock-identity', 'path': '~/BraxDeviceToolkit/installs/mock-identity', 'restored_from': backup,
                'partitions': list(review['writes']),
                'first_start': {'confirmed': True, 'fingerprint': device.get('fingerprint'),
                                'message': 'The phone started again (simulated).'},
                'check': 'Check the IMEIs (dial *#06#), the Wi-Fi and Bluetooth addresses and the serial on the phone.'}

    def _restore_review(self, review, device, path, backup):
        """The real rules that need no files: the backup must exist, be verified, of this phone and of the package's OS."""
        package = self._prepared[str(path)]['public']
        row = next((r for r in self._records.list() if r['kind'] == 'image' and r['id'] == backup), None)
        if row is None:
            raise ValueError('The device image backup was not found on this PC.')
        checks = review['checks']
        label = row.get('os_label') or 'the backup'
        checks.append({'level': 'pass', 'text': f'Device image of {row["created"][:10]} ({label}): manifest checksum matches'})
        if review.get('serial') and row['serial'] != review['serial']:
            checks.append({'level': 'block', 'text': install_jobs.OTHER_PHONE.format(serial=row['serial'])})
        if row.get('os') != package['family']:
            checks.append({'level': 'block', 'text': f'The backup was made on {label}, but the package is '
                           f'{package["os_label"]}. Choose the {label} package: it gives the partition table the backup needs.'})
        if package.get('from_backup'):
            checks[0] = {'level': 'pass', 'text': f'No download needed: the {package["os_label"]} partition table and '
                                                  'the first-stage loader are built into the app'}
        else:
            checks.append({'level': 'pass', 'text': f'The backup is the same build as {package["name"]}'})
        from_package = [n for n in MOCK_IMAGES if n in install_jobs.spflash_install.RESTORE_FROM_PACKAGE]
        from_backup = [n for n in MOCK_IMAGES if n not in from_package]
        review.update(
            blocked=any(c['level'] == 'block' for c in checks), method='upgrade',
            method_label=install_jobs.METHOD_LABELS['upgrade'], downgrade=False,
            data={'must_wipe': True, 'wipe': True, 'reason': install_jobs.RESTORE_ERASES},
            writes=from_backup + from_package, bytes=10_600_000_000, confirm_word=install_jobs.RESTORE_WORD,
            restore={'id': row['id'], 'created': row['created'], 'os_label': row.get('os_label'),
                     'from_backup': from_backup, 'from_package': from_package,
                     'without_package': bool(package.get('from_backup'))})
        return review

    def run(self, ctx, device, connected, path, wipe, typed, rescue=None, backup=None):
        from brax_snwriter.app.jobs import NothingWritten
        ctx.step(install_jobs.INSTALL_STEPS[0])
        try:
            review = self.review(device, connected, path, wipe, rescue=rescue, backup=backup)
            if review.get('rescue'):
                device = {'serial': review['serial'], 'fingerprint': None}
            blocks = [c['text'] for c in review['checks'] if c['level'] == 'block']
            if blocks:
                raise ValueError(blocks[0])
            if review['data']['must_wipe'] and wipe is not True:
                raise ValueError(review['data']['reason'])
            if typed != review['confirm_word']:
                raise ValueError(f'Type {review["confirm_word"]} to confirm the {"restore" if backup is not None else "install"}.')
        except ValueError as exc:
            raise NothingWritten(f'{exc} Nothing was written to the phone.') from None
        package = review['package']
        ctx.restart_requested()
        self._wait(ctx, install_jobs.INSTALL_STEPS[1:2])
        ctx.log({'msg': install_jobs.DO_NOT_UNPLUG + ' (simulated)', 'level': 'info'})
        self._wait(ctx, install_jobs.INSTALL_STEPS[2:3], parts=10)
        ctx.step(install_jobs.INSTALL_STEPS[3])
        time.sleep(self._step_seconds)
        wiped = review['data']['wipe']
        first = self._first_start(ctx, device['serial'], package, True) if wiped else {
            'confirmed': True, 'fingerprint': device.get('fingerprint'),
            'message': f'The phone started and reports {package["os_label"]} (simulated).'}
        return {'record_id': 'mock-install', 'path': '~/BraxDeviceToolkit/installs/mock-install',
                'package': package['name'], 'os_label': package['os_label'], 'version': package['version'],
                'partitions': len(review['writes']), 'wiped': wiped, 'method': review['method'],
                'restored_from': review['restore']['id'] if backup is not None else None, 'first_start': first}


class MockPcSetup(pcsetup_jobs.PcSetupService):
    """A simulated Setup: the real rows and wording; SP Flash Tool and the udev rules start missing.

    A fix downloads and installs nothing: it waits and marks the row as fixed.
    """

    def __init__(self, data_root, step_seconds):
        super().__init__(data_root, host='linux')
        self._step_seconds = step_seconds
        self._fixed = {'platform-tools', 'dialout'}

    def _row(self, row_id):
        package = pcsetup_jobs.PACKAGES['linux'].get(row_id)
        if row_id in self._fixed:
            status, detail, trust = {
                'platform-tools': ('ok', '37.0.3 · ~/BraxDeviceToolkit/tools/platform-tools/37.0.3/platform-tools/adb', 'Google · checksum'),
                'spflash': ('ok', '~/BraxDeviceToolkit/tools/sp-flash-tool/v6.2228/SP_Flash_Tool_v6.2228_Linux/SPFlashToolV6.sh', 'Brax signature'),
                'udev': ('ok', '/etc/udev/rules.d/70-brax3.rules · also keeps ModemManager off the phone', 'Built into the app'),
                'dialout': ('ok', 'You are in the dialout group.', None),
                'shell': ('ok', '~/BraxDeviceToolkit/tools/platform-tools/37.0.3/platform-tools is on PATH in ~/.bashrc. '
                                'Open a new terminal to use adb and fastboot.', None)}[row_id]
        elif row_id == 'shell':
            status, trust = 'optional', None
            detail = ('adb and fastboot do not run in a terminal. Fix adds '
                      '~/BraxDeviceToolkit/tools/platform-tools/37.0.3/platform-tools to PATH in ~/.bashrc.')
        else:
            status, trust = 'missing', None
            detail = ('Not found. Fix installs v6.2228 from the Brax downloads page.' if row_id == 'spflash' else
                      "Without them the phone's ports need root, and ModemManager may probe the phone while it starts.")
        return {'id': row_id, 'name': pcsetup_jobs.NAMES[row_id], 'status': status,
                'status_label': pcsetup_jobs.STATUS_LABELS[status], 'detail': detail, 'trust': trust,
                'source': package.source if package else 'Built into the app' if row_id == 'udev' else 'This PC',
                'fixable': status != 'ok', 'admin': row_id in pcsetup_jobs.ADMIN,
                'version': package.version if package else None, 'size': package.size if package else None}

    def fix(self, ctx, ids):
        if not isinstance(ids, (list, tuple)) or not ids or any(i not in pcsetup_jobs.ROWS['linux'] for i in ids):
            raise ValueError('Choose what to fix from the checklist.')
        for index, row_id in enumerate(ids):
            ctx.step(pcsetup_jobs.NAMES[row_id])
            for part in range(1, 5):
                time.sleep(self._step_seconds / 2)
                if ctx.cancelled:
                    raise JobCancelled()
                ctx.progress(part * 25, 100, log=False)
            self._fixed.add(row_id)
            ctx.log({'msg': f'Setup: {pcsetup_jobs.NAMES[row_id]} fixed (simulated)', 'level': 'ok'})
        return {'fixed': list(ids), 'failed': {}, **self.check()}


class MockSupport(SupportService):
    """A simulated support bundle: the real collect, review and save, with made-up phone output.

    The bundle is a real zip in support/, named ..._simulated.zip and marked simulated in bundle.json.
    """

    simulated = True

    def __init__(self, data_root, bus, step_seconds):
        super().__init__(data_root, adb_path=lambda: 'adb', runner=self._shell, popen=self._bugreport_process,
                         reachable=lambda adb, serial: True, poll=min(0.3, step_seconds),
                         session=lambda: [e for e in bus.history(2000) if e.get('type') == 'activity'],
                         identifiers=lambda serial: ['490154203237518', '356938035643809'])
        self._step_seconds = step_seconds

    def _shell(self, argv, **_kwargs):
        import subprocess
        time.sleep(self._step_seconds / 3)
        serial, command = argv[2], argv[-1]
        if command == 'dmesg':  # as a release build answers
            return subprocess.CompletedProcess(argv, 1, b'', b'dmesg: klogctl: Permission denied\n')
        text = f'(simulated output of: {command})\n[ro.serialno]: [{serial}]\nimei 490154203237518\n'
        return subprocess.CompletedProcess(argv, 0, text.encode('utf-8'), b'')

    def _bugreport_process(self, argv, **_kwargs):
        service = self

        class Process:
            returncode = None

            def communicate(self, timeout=None):
                import zipfile
                time.sleep(service._step_seconds)
                with zipfile.ZipFile(argv[-1], 'w') as report:
                    report.writestr('bugreport.txt', f'(simulated bugreport)\nserial {argv[2]}\n')
                self.returncode = 0
                return b'', None

            def poll(self):
                return self.returncode

            def kill(self):
                self.returncode = -9

        return Process()


class MockIdentity(IdentityService):
    """Simulated phones for the identity session: SIM 1 reads empty, SIM 2 matches the backup.

    Prepare, leave, review and the write refusals are the real ones; only phone access is
    simulated. Like the real link, entering service mode is refused while the phone is in it.
    """

    pending_name = 'mock-identity-pending-verify.json'  # never mistaken for a real unverified write

    def __init__(self, data_root, records, step_seconds):
        super().__init__(data_root, records=records)
        self._step_seconds = step_seconds
        self._phones = {}       # serial -> simulated IMEIs on the phone
        self._in_meta = set()   # serials of phones in service mode

    def _pause(self, ctx):
        time.sleep(self._step_seconds)
        if ctx.cancelled:
            raise JobCancelled()

    def _phone(self, serial):
        if serial not in self._phones:
            backup = self._backup(serial)
            self._phones[serial] = {'imei1': None,
                                    'imei2': (backup or {}).get('values', {}).get('imei2') or '356938035643809'}
        return self._phones[serial]

    def _enter_meta(self, ctx, device, profile, by_hand=False):
        if device['serial'] in self._in_meta:
            raise ValueError('selected physical port already has a META/preloader endpoint; inspect first')
        manual = not profile.adb and by_hand
        if not profile.adb and not by_hand:
            _auto_restart(ctx, self._step_seconds)
        if manual:
            ctx.log({'msg': 'Restart the phone now (simulated)', 'level': 'warn'})
            ctx.awaiting_restart(True, deadline=_deadline(META_WINDOW))
        try:
            self._pause(ctx)
        finally:
            if manual:
                ctx.awaiting_restart(False)
        self._in_meta.add(device['serial'])
        return {'port': self._port_of(device['serial']), 'usb_location': device.get('usb_location')}

    @staticmethod
    def _port_of(serial):
        return f'/dev/ttyACM{serial[-1]}'

    def _port_present(self, port):
        return any(self._port_of(serial) == port for serial in self._in_meta)

    def _leave_meta(self, ctx, port, device, profile):
        self._pause(ctx)
        self._in_meta.discard(device['serial'])
        return {'normal_confirmed': bool(profile.adb)}

    def _read_identity(self, port, serial, profile):
        time.sleep(self._step_seconds)
        phone = self._phone(serial)
        current = {'serial': serial, 'imei1': phone['imei1'], 'imei2': phone['imei2'], 'bluetooth': None, 'wifi': None}
        return current, [slot for slot in (1, 2) if not phone[f'imei{slot}']], False

    def write(self, ctx, prepared, reviewed, legal_ack):
        check_write(prepared, reviewed, legal_ack)
        for slot in reviewed['initialize_blank']:
            ctx.log({'msg': f'Initialising empty IMEI record for SIM {slot}', 'level': 'warn'})
        for step in WRITE_STEPS:
            ctx.step(step)
            self._pause(ctx)
        serial = prepared['device']['serial']
        self._phone(serial).update({f: v for f, v in reviewed['values'].items() if f in ('imei1', 'imei2')})
        record = '20261203T100600Z-mockidentity'
        self._remember_written(ctx, {'values': dict(reviewed['values']), 'record': record, 'serial': serial,
                                     'mac': False})
        return {'record': record, 'written': True, 'values': reviewed['values'],
                'initialized_blank': reviewed['initialize_blank'], 'reboot_persistence_verified': False}

    def verify(self, ctx, prepared, reviewed):
        written = self._written
        if not written:
            raise nothing_written('Nothing was written in this session, so there is nothing to verify')
        if reviewed['values'] != written['values']:
            raise nothing_written('These values differ from the ones written. Review again')
        profile = profiles.by_name(prepared['profile'])
        device = prepared['device']
        ctx.step(VERIFY_STEPS[0])
        if prepared['in_meta']:
            self._leave_meta(ctx, prepared['port'], device, profile)
            prepared['in_meta'] = False
        ctx.step(VERIFY_STEPS[1])
        # Just out of service mode, the phone is not back on ADB yet: it is restarted by hand.
        prepared.update(port=self._enter_meta(ctx, device, profile, by_hand=True)['port'], in_meta=True)
        ctx.step(VERIFY_STEPS[2])
        self._pause(ctx)
        ctx.step(VERIFY_STEPS[3])
        normal = self._leave_meta(ctx, prepared['port'], device, profile)
        prepared['in_meta'] = False
        self._end_session()
        return {'record': written['record'], 'values': written['values'], 'reboot_persistence_verified': True,
                'mac_records_verified': False, 'normal_confirmed': normal['normal_confirmed']}


def build_services(bus, data_root, step_seconds=STEP_SECONDS, scenario=None):
    scenario = scenario or os.environ.get('BX_MOCK') or 'normal'
    if scenario not in SCENARIOS:
        raise ValueError(f'Unknown BX_MOCK scenario "{scenario}"; use one of {", ".join(SCENARIOS)}')
    registry = {kind: (_fake_job(step_seconds), kind != 'read_info') for kind in JOB_KINDS}
    monitor, records = MockMonitor(bus, SCENARIOS[scenario]), MockRecords()
    identity = MockIdentity(data_root, records, step_seconds)
    registry.update(_records_jobs(records, monitor, step_seconds))
    registry.update(identity_jobs.job_kinds(identity, monitor))
    dump = MockDump(data_root, records, step_seconds)
    registry.update(dump_jobs.job_kinds(dump, monitor))
    data = MockData(data_root, records, step_seconds)
    registry.update(data_jobs.job_kinds(data, monitor))
    full = MockFull(data_root, records, step_seconds)
    registry.update(full_jobs.job_kinds(full, monitor))
    support = MockSupport(data_root, bus, step_seconds)
    pcsetup = MockPcSetup(data_root, step_seconds)
    install = MockInstall(data_root, dump, records, step_seconds)
    registry.update(install_jobs.job_kinds(install, monitor))
    registry.update(pcsetup_jobs.job_kinds(pcsetup))
    registry.update(support_jobs.job_kinds(support, monitor))
    identity_jobs.announce_pending(identity, bus)
    jobs = MockJobRunner(bus, data_root, MOCK_RECOVERY) if scenario == 'recovery' else JobRunner(bus, data_root)
    # Simulated: no downloads page is read; the check always finds nothing newer.
    update = update_jobs.UpdateService(data_root, emit=lambda state: bus.emit({'type': 'update', **state}),
                                       package=lambda: None, index=lambda url: [])
    return Services(monitor=monitor, jobs=jobs, identity=identity, records=records, dump=dump, data=data, full=full,
                    update=update, support=support, pcsetup=pcsetup, install=install, registry=registry, simulated=True)
