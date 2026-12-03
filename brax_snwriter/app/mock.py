"""Simulated services for --mock runs and tests. Matches the preview device in web/js/mock.js."""
import time
from dataclasses import asdict
from datetime import datetime, timezone

from brax_snwriter import profiles
from brax_snwriter.app.api import ApiError, Services
from brax_snwriter.app.bus import activity_event
from brax_snwriter.app.devices import DeviceSnapshot
from brax_snwriter.app.jobs import JobCancelled, JobRunner
from brax_snwriter.app.services import identity as identity_jobs
from brax_snwriter.app.services.identity import VERIFY_STEPS, WRITE_STEPS, IdentityService, check_write
from brax_snwriter.app.services.meta import nothing_written
from brax_snwriter.app.services.records import (BACKUP_STEPS, RESTORE_STEPS, build_plan, identity_support,
                                                snapshot_values)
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
JOB_KINDS = ('read_info', 'write_identity', 'restore', 'flash')
STEP_SECONDS = 0.3


class MockMonitor:
    def __init__(self, bus):
        self._bus = bus
        self._devices = [dict(MOCK_DEVICE), dict(MOCK_UT_DEVICE)]
        self._selected = MOCK_DEVICE['serial']
        bus.emit(activity_event('Running with simulated devices - no phone is connected'))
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

    def select(self, serial):
        if not any(d['serial'] == serial for d in self._devices):
            raise ApiError('unknown_device', f'No device {serial}')
        self._selected = serial
        self._bus.emit({'type': 'devices', 'devices': self.devices(), 'selected': serial})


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


class MockRecords:
    """In-memory identity backups; plans use the real rules."""

    def __init__(self):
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
                 'path': f'~/BraxDeviceToolkit/snapshots/{rid}', 'values': {}}
                for rid, (created, snap) in self._records.items()]
        return sorted(rows, key=lambda r: r['created'], reverse=True)

    def latest_identity(self, serial):
        return next((r for r in self.list() if r['serial'] == serial), None)

    def identity_values(self, record_id):
        return snapshot_values(self._records[record_id][1])

    def restore_plan(self, record_id, device, include_identity):
        if record_id not in self._records:
            raise ValueError(f'No identity backup {record_id}')
        return build_plan(record_id, self._records[record_id][1], device, include_identity)

    def add(self, serial):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        rid = now.strftime('%Y%m%dT%H%M%SZ') + '-mock' + now.strftime('%H%M%S%f')[:8]
        self._records[rid] = (now.isoformat(), _snapshot(serial, '490154203237518', '356938035643809'))
        return rid


def _steps(ctx, steps, step_seconds):
    for i, step in enumerate(steps, 1):
        ctx.step(step)
        time.sleep(step_seconds)
        ctx.progress(i, len(steps))


def _records_jobs(records, monitor, step_seconds):
    def backup(ctx, params):
        device = asdict(monitor.selected())
        support = identity_support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        if support['restart_needed']:
            ctx.log({'msg': 'Restart the phone now (simulated)', 'level': 'warn'})
        _steps(ctx, BACKUP_STEPS, step_seconds)
        if ctx.cancelled:
            raise JobCancelled()
        return {'record_id': records.add(device['serial']), 'normal_confirmed': False}

    def restore(ctx, params):
        device = asdict(monitor.selected())
        try:
            plan = records.restore_plan(params.get('record_id'), device, bool(params.get('include_identity')))
        except ValueError as exc:
            raise nothing_written(exc) from exc
        if plan['needs_legal_ack'] and params.get('legal_ack') is not True:
            raise nothing_written('Copying identity from another phone needs the legal acknowledgment')
        if not plan['restore']:
            raise nothing_written('Nothing to restore: every value in this backup is left out for this phone')
        _steps(ctx, RESTORE_STEPS, step_seconds)
        return {'restored': [i['value'] for i in plan['restore']], 'written': True, 'verified': True,
                'initialized_blank': [], 'normal_confirmed': False,
                'message': 'IMEIs restored and verified after a restart (simulated).'}

    return {'records.backup': (backup, False), 'records.restore': (restore, True)}


class MockIdentity(IdentityService):
    """Simulated phones for the identity session: SIM 1 reads empty, SIM 2 matches the backup.

    Prepare, leave, review and the write refusals are the real ones; only phone access is
    simulated. Like the real link, entering service mode is refused while the phone is in it.
    """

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

    def _enter_meta(self, ctx, device, profile):
        if device['serial'] in self._in_meta:
            raise ValueError('selected physical port already has a META/preloader endpoint; inspect first')
        if not profile.adb:
            ctx.log({'msg': 'Restart the phone now (simulated)', 'level': 'warn'})
        self._pause(ctx)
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
        self._written = {'values': dict(reviewed['values']), 'record': record, 'serial': serial, 'mac': False}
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
        prepared.update(port=self._enter_meta(ctx, device, profile)['port'], in_meta=True)
        ctx.step(VERIFY_STEPS[2])
        self._pause(ctx)
        ctx.step(VERIFY_STEPS[3])
        normal = self._leave_meta(ctx, prepared['port'], device, profile)
        prepared['in_meta'] = False
        self._prepared = self._written = None
        return {'record': written['record'], 'values': written['values'], 'reboot_persistence_verified': True,
                'mac_records_verified': False, 'normal_confirmed': normal['normal_confirmed']}


def build_services(bus, data_root, step_seconds=STEP_SECONDS):
    registry = {kind: (_fake_job(step_seconds), kind != 'read_info') for kind in JOB_KINDS}
    monitor, records = MockMonitor(bus), MockRecords()
    identity = MockIdentity(data_root, records, step_seconds)
    registry.update(_records_jobs(records, monitor, step_seconds))
    registry.update(identity_jobs.job_kinds(identity, monitor))
    return Services(monitor=monitor, jobs=JobRunner(bus, data_root), identity=identity, records=records,
                    registry=registry)
