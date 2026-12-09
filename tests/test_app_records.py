import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from brax_snwriter import platform_support, profiles
from brax_snwriter.advanced_records import save_snapshot
from brax_snwriter.app.jobs import NothingWritten
from brax_snwriter.app.services import meta
from brax_snwriter.app.services import records as records_module
from brax_snwriter.app.services.records import RecordsService
from brax_snwriter.imei import encode_record


def setUpModule():
    # Ubuntu Touch identity is refused up front on Windows in this beta (services/meta.platform_refusal).
    # These tests exercise the Linux flow, so they run it as on Linux on every CI platform.
    patcher = mock.patch.object(platform_support, 'IS_WINDOWS', False)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


IMEI1, IMEI2 = '490154203237518', '356938035643809'
OTHER1, OTHER2 = '352099001761481', '358240051111110'
SERIAL, OTHER_SERIAL = 'BX3UTPHONE000001', 'BX3UTPHONE000002'
BLANK = b'\xff' * 10


def ut_device(serial=SERIAL, **extra):
    device = {'serial': serial, 'mode': 'normal', 'model': 'BraX3', 'os_family': 'ubuntu-touch',
              'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'profile': 'ubuntu-touch',
              'supported': True, 'unsupported_reason': None, 'usb_location': '1-2', 'port': None}
    device.update(extra)
    return device


def iode_device():
    return ut_device(os_family='iodeos', fingerprint=profiles.IODEOS.fingerprint, profile='iodeos')


def imei_records(first=IMEI1, second=IMEI2):
    records = {i: BLANK for i in range(1, 11)}
    records[1], records[2] = encode_record(first), encode_record(second)
    return records


def snapshot(serial=SERIAL, first=IMEI1, second=IMEI2):
    return {'serial': serial, 'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'profile': 'ubuntu-touch',
            'imeis': {str(i): data.hex() for i, data in imei_records(first, second).items()}}


BT_MAC = 'D8:3E:EF:00:00:B3'


def adb_snapshot(serial=SERIAL, imei2=IMEI2, bt_mac=BT_MAC):
    return {'serial': serial, 'fingerprint': profiles.IODEOS.fingerprint, 'profile': 'iodeos', 'source': 'adb',
            'values': {'imei1': IMEI1, 'imei2': imei2, 'bt_mac': bt_mac}}


def values_of(records):
    out = {}
    for i, data in records.items():
        out[i] = {'imei': records_module.decode_record(data), 'valid': True} if data != BLANK \
            else {'valid': False, 'reason': 'blank'}
    return out


class FakeCtx:
    def __init__(self):
        self.steps, self.logs, self.record_dir, self.cancelled = [], [], None, False
        self.restart_flags = []

    def step(self, name):
        self.steps.append(name)

    def log(self, entry):
        self.logs.append(entry)

    def progress(self, done, total, log=True):
        pass

    def awaiting_restart(self, waiting, deadline=None):
        self.deadlines = getattr(self, 'deadlines', []) + [deadline]
        self.restart_flags.append(waiting)


class RecordsTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = RecordsService(self.root, adb_path=lambda: None)

    def save(self, name, snap):
        save_snapshot(snap, self.root / 'snapshots' / name)
        return name


class RecordsListTests(RecordsTestBase):
    def test_list_newest_first(self):
        self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        self.save('20261201T100000Z-bbbbbbbbbbbb', snapshot())
        self.save('20261115T100000Z-cccccccccccc', snapshot(OTHER_SERIAL))
        (self.root / 'snapshots' / '20261115T100000Z-cccccccccccc' / 'snapshot.sha256').unlink()
        (self.root / 'snapshots' / '20261115T100000Z-cccccccccccc' / 'snapshot.sha256').write_text('0' * 64)
        listed = self.service.list()
        self.assertEqual([r['id'] for r in listed], ['20261201T100000Z-bbbbbbbbbbbb',
                                                    '20261115T100000Z-cccccccccccc',
                                                    '20261101T100000Z-aaaaaaaaaaaa'])
        first = listed[0]
        self.assertTrue({'id', 'kind', 'serial', 'created', 'verified', 'path'} <= set(first))
        self.assertEqual((first['kind'], first['serial'], first['verified']), ('identity', SERIAL, True))
        self.assertEqual(first['created'], '2026-12-01T10:00:00+00:00')
        self.assertEqual(Path(first['path']), self.root / 'snapshots' / '20261201T100000Z-bbbbbbbbbbbb')
        self.assertFalse(listed[1]['verified'])

    def test_list_empty_without_snapshots(self):
        self.assertEqual(self.service.list(), [])

    def test_latest_identity_by_serial(self):
        self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        self.save('20261201T100000Z-bbbbbbbbbbbb', snapshot(OTHER_SERIAL))
        self.save('20261105T100000Z-cccccccccccc', snapshot())
        self.assertEqual(self.service.latest_identity(SERIAL)['id'], '20261105T100000Z-cccccccccccc')
        self.assertEqual(self.service.latest_identity(OTHER_SERIAL)['id'], '20261201T100000Z-bbbbbbbbbbbb')
        self.assertIsNone(self.service.latest_identity('BX3UNKNOWN000000'))


class DumpListingTests(RecordsTestBase):
    def dump(self, name, manifest, tamper=False):
        folder = self.root / 'dumps' / name
        folder.mkdir(parents=True)
        payload = json.dumps(manifest, sort_keys=True).encode()
        (folder / 'manifest.json').write_bytes(payload)
        (folder / 'manifest.sha256').write_text('0' * 64 if tamper else hashlib.sha256(payload).hexdigest())
        return folder

    def test_records_list_includes_dumps(self):
        self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        manifest = {'serial': SERIAL, 'macs': {'wifi_mac': 'D8:3E:EF:00:00:23', 'bt_mac': BT_MAC},
                    'partitions': {name: {'size': 1, 'sha256': '0' * 64} for name in ('proinfo', 'nvdata')}}
        folder = self.dump('20261201T100000Z-bbbbbbbbbbbb', manifest)
        self.dump('20261115T100000Z-cccccccccccc', dict(manifest, macs=None), tamper=True)
        (self.root / 'dumps' / '20261120T100000Z-dddddddddddd').mkdir()  # failed dump: no manifest
        listed = self.service.list()
        self.assertEqual([(r['id'], r['kind'], r['verified']) for r in listed],
                         [('20261201T100000Z-bbbbbbbbbbbb', 'dump', True),
                          ('20261115T100000Z-cccccccccccc', 'dump', False),
                          ('20261101T100000Z-aaaaaaaaaaaa', 'identity', True)])
        self.assertEqual(listed[0]['values'], {'Wi-Fi MAC': 'D8:3E:EF:00:00:23', 'Bluetooth MAC': BT_MAC,
                                               'Partitions': '2'})
        self.assertEqual((listed[0]['serial'], Path(listed[0]['path'])), (SERIAL, folder))
        self.assertEqual(listed[1]['values']['Wi-Fi MAC'], '(unknown)')
        self.assertEqual(self.service.latest_identity(SERIAL)['id'], '20261101T100000Z-aaaaaaaaaaaa')


class RestorePlanTests(RecordsTestBase):
    def test_restore_same_serial_plan(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        self.assertTrue(plan['same_serial'])
        self.assertEqual([(i['field'], i['value']) for i in plan['restore']], [('imei1', IMEI1), ('imei2', IMEI2)])
        self.assertEqual(plan['skip'], [])
        self.assertFalse(plan['needs_legal_ack'])

    def test_restore_other_serial_requires_opt_in_and_ack(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot(OTHER_SERIAL, OTHER1, OTHER2))
        plan = self.service.restore_plan(record, ut_device(), False)
        self.assertFalse(plan['same_serial'])
        self.assertEqual(plan['restore'], [])
        self.assertEqual([i['field'] for i in plan['skip']], ['imei1', 'imei2'])
        self.assertFalse(plan['needs_legal_ack'])
        opted = self.service.restore_plan(record, ut_device(), True)
        self.assertEqual([i['value'] for i in opted['restore']], [OTHER1, OTHER2])
        self.assertTrue(opted['needs_legal_ack'])

    def test_restore_refused_without_ack(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot(OTHER_SERIAL, OTHER1, OTHER2))
        plan = self.service.restore_plan(record, ut_device(), True)
        with mock.patch.object(records_module, 'enter_meta') as enter, \
                mock.patch.object(records_module, 'write_assigned') as write:
            with self.assertRaisesRegex(NothingWritten, 'acknowledgment. Nothing was written'):
                self.service.restore(FakeCtx(), plan, False)
        enter.assert_not_called()
        write.assert_not_called()

    def test_blank_backup_record_is_skipped(self):
        snap = snapshot()
        snap['imeis']['2'] = BLANK.hex()
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snap)
        plan = self.service.restore_plan(record, ut_device(), False)
        self.assertEqual([i['field'] for i in plan['restore']], ['imei1'])
        self.assertEqual([i['field'] for i in plan['skip']], ['imei2'])

    def test_serial_record_is_skipped_on_ubuntu_touch(self):
        snap = snapshot()
        snap['product'] = bytes(1024).hex()
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snap)
        plan = self.service.restore_plan(record, ut_device(), False)
        self.assertEqual([i['field'] for i in plan['skip']], ['serial'])

    def test_tampered_backup_is_refused(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        (self.root / 'snapshots' / record / 'snapshot.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            self.service.restore_plan(record, ut_device(), False)

    def test_unknown_record_is_refused(self):
        for record in ('nope', '../snapshots', ''):
            with self.assertRaises(ValueError):
                self.service.restore_plan(record, ut_device(), False)

    def test_plan_refused_on_iodeos(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        with self.assertRaisesRegex(ValueError, '^Identity restore is not available on iodéOS: it writes the IMEIs through service mode'):
            self.service.restore_plan(record, iode_device(), False)

    def test_restore_plan_refuses_adb_snapshot(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', adb_snapshot(SERIAL))
        for device in (ut_device(), iode_device()):
            with self.assertRaisesRegex(ValueError, '^Identity restore is not available on iodéOS: it writes the IMEIs through service mode'):
                self.service.restore_plan(record, device, False)


class AdbSnapshotTests(RecordsTestBase):
    def test_iodeos_support_is_adb_backup_only(self):
        self.assertEqual(self.service.support(iode_device()),
                         {'supported': True, 'reason': None, 'method': 'adb',
                          'operations': ['imei', 'serial', 'bt_mac'], 'restart_needed': False,
                          'restore_supported': False})
        self.assertEqual(profiles.IODEOS.operations, frozenset())
        meta_support = self.service.support(ut_device())
        self.assertEqual((meta_support['method'], meta_support['restore_supported']), ('meta', True))
        refused = self.service.support(None)
        self.assertEqual((refused['supported'], refused['method'], refused['restore_supported']),
                         (False, None, False))

    def test_adb_snapshot_fields_and_listing(self):
        self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        self.save('20261201T100000Z-bbbbbbbbbbbb', adb_snapshot(SERIAL))
        self.assertEqual(records_module.snapshot_values(adb_snapshot(SERIAL)),
                         {'serial': SERIAL, 'imei1': IMEI1, 'imei2': IMEI2, 'bt_mac': BT_MAC})
        latest = self.service.latest_identity(SERIAL)
        self.assertEqual(latest['id'], '20261201T100000Z-bbbbbbbbbbbb')
        self.assertEqual(latest['values'], {'Serial number': SERIAL, 'IMEI · SIM 1': IMEI1,
                                            'IMEI · SIM 2': IMEI2, 'Bluetooth MAC': BT_MAC})
        self.assertEqual(len(self.service.list()), 2)
        self.assertEqual(self.service.identity_values('20261201T100000Z-bbbbbbbbbbbb')['bt_mac'], BT_MAC)


class EngineFakes:
    """Patches the phone-facing calls of the records module; records what the job did."""

    def __init__(self, test, reads):
        self.reads = list(reads)
        self.writes = []
        self.left = []
        patches = {
            'enter_meta': mock.patch.object(records_module, 'enter_meta', side_effect=self._enter),
            'leave_meta': mock.patch.object(records_module, 'leave_meta', side_effect=self._leave),
            'open_serial': mock.patch.object(records_module, 'open_serial', side_effect=lambda port: mock.MagicMock()),
            'ModemSession': mock.patch.object(records_module, 'ModemSession'),
            'inspect_imeis': mock.patch.object(records_module, 'inspect_imeis', side_effect=self._inspect),
            'write_assigned': mock.patch.object(records_module, 'write_assigned', side_effect=self._write),
        }
        self.mocks = {}
        for name, patcher in patches.items():
            self.mocks[name] = patcher.start()
            test.addCleanup(patcher.stop)

    def _enter(self, ctx, device, profile, adb, operation='imei'):
        return {'port': '/dev/ttyACM0', 'usb_location': '1-2'}

    def _leave(self, ctx, port, device, profile, adb, expected_after=None):
        self.left.append(port)
        return {'state': 'meta_exited', 'normal_confirmed': False}

    def _inspect(self, session, serial):
        records = self.reads.pop(0)
        return {'serial': serial}, records, values_of(records)

    def _write(self, session, serial, imeis, directory, initialize_blank=False):
        self.writes.append((serial, list(imeis), Path(directory), initialize_blank))
        Path(directory).mkdir(parents=True)
        return {'status': 'assigned_values_written_and_read_back'}


class MadeOnTests(unittest.TestCase):
    """Every backup says which OS it was made on, so a phone can have backups of several."""

    def test_label_from_the_saved_label_or_the_profile(self):
        from brax_snwriter.app.services.records import made_on
        self.assertEqual(made_on({'profile': 'iodeos', 'os_label': 'iodéOS 7.10'}), {'os': 'iodeos', 'os_label': 'iodéOS 7.10'})
        self.assertEqual(made_on({'profile': 'ubuntu-touch'}), {'os': 'ubuntu-touch', 'os_label': 'Ubuntu Touch'})
        self.assertEqual(made_on({'profile': 'something'}), {'os': None, 'os_label': None})
        self.assertEqual(made_on(None), {'os': None, 'os_label': None})


class BackupTests(RecordsTestBase):
    def test_backup_identity_saves_snapshot(self):
        fakes = EngineFakes(self, [imei_records()])
        ctx = FakeCtx()
        result = self.service.backup_identity(ctx, ut_device())
        folder = Path(result['path'])
        self.assertEqual(folder.parent, self.root / 'snapshots')
        payload = (folder / 'snapshot.json').read_bytes()
        self.assertEqual((folder / 'snapshot.sha256').read_text(), hashlib.sha256(payload).hexdigest())
        saved = json.loads(payload)
        self.assertEqual((saved['serial'], saved['profile']), (SERIAL, 'ubuntu-touch'))
        self.assertNotIn('product', saved)
        self.assertEqual(fakes.left, ['/dev/ttyACM0'])
        self.assertEqual(ctx.steps, ['Enter service mode', 'Read identity', 'Save backup', 'Back to normal'])
        self.assertEqual(self.service.latest_identity(SERIAL)['id'], folder.name)
        self.assertEqual(fakes.writes, [])

    def test_failed_backup_tells_how_to_restart_a_phone_left_in_service_mode(self):
        fakes = EngineFakes(self, [])
        fakes.mocks['inspect_imeis'].side_effect = OSError('port busy')
        with self.assertRaisesRegex(OSError, 'port busy.*hold the power button'):
            self.service.backup_identity(FakeCtx(), ut_device())

    def test_adb_backup_saves_snapshot_without_meta(self):
        fakes = EngineFakes(self, [])
        self.service = RecordsService(self.root, adb_path=lambda: '/opt/adb')
        read = {'serial': SERIAL, 'fingerprint': profiles.IODEOS.fingerprint, 'imei1': IMEI1, 'imei2': None,
                'bt_mac': BT_MAC}
        ctx = FakeCtx()
        with mock.patch.object(records_module.adb_identity, 'read_identity', return_value=read) as reader:
            result = self.service.backup_identity(ctx, iode_device())
        reader.assert_called_once_with('/opt/adb', SERIAL)
        fakes.mocks['enter_meta'].assert_not_called()
        fakes.mocks['leave_meta'].assert_not_called()
        self.assertEqual(ctx.steps, ['Read identity', 'Save backup'])
        self.assertEqual(ctx.restart_flags, [])
        folder = Path(result['path'])
        self.assertEqual(folder.parent, self.root / 'snapshots')
        payload = (folder / 'snapshot.json').read_bytes()
        self.assertEqual((folder / 'snapshot.sha256').read_text(), hashlib.sha256(payload).hexdigest())
        self.assertEqual(json.loads(payload), {'serial': SERIAL, 'fingerprint': profiles.IODEOS.fingerprint,
                                               'profile': 'iodeos', 'source': 'adb',
                                               'values': {'imei1': IMEI1, 'imei2': None, 'bt_mac': BT_MAC}})
        self.assertEqual((result['method'], result['normal_confirmed']), ('adb', True))
        self.assertEqual(result['values']['IMEI · SIM 1'], IMEI1)
        logged = ' '.join(entry['msg'] for entry in ctx.logs)
        self.assertNotIn(IMEI1, logged)
        self.assertNotIn(BT_MAC, logged)
        self.assertIn('7518', logged)
        self.assertEqual(self.service.latest_identity(SERIAL)['id'], folder.name)

    def test_adb_backup_needs_adb(self):
        with self.assertRaisesRegex(ValueError, 'ADB was not found'):
            self.service.backup_identity(FakeCtx(), iode_device())

    def test_adb_backup_read_failure_saves_nothing(self):
        self.service = RecordsService(self.root, adb_path=lambda: '/opt/adb')
        with mock.patch.object(records_module.adb_identity, 'read_identity',
                               side_effect=ValueError('ADB did not answer in time')):
            with self.assertRaisesRegex(ValueError, 'ADB did not answer'):
                self.service.backup_identity(FakeCtx(), iode_device())
        self.assertEqual(self.service.list(), [])

    def test_restore_refused_on_iodeos_even_with_a_plan(self):
        plan = {'needs_legal_ack': False, 'device': iode_device(), 'restore': [{'field': 'imei1', 'value': IMEI1}]}
        with self.assertRaisesRegex(NothingWritten, 'which iodéOS does not have'):
            self.service.restore(FakeCtx(), plan, False)

    def test_backup_refused_on_unsupported_device(self):
        fakes = EngineFakes(self, [])
        device = ut_device(supported=False, unsupported_reason='BaseOS is not supported in this beta')
        with self.assertRaisesRegex(ValueError, 'BaseOS is not supported'):
            self.service.backup_identity(FakeCtx(), device)
        fakes.mocks['enter_meta'].assert_not_called()


class RestoreTests(RecordsTestBase):
    def test_restore_writes_then_verifies_after_restart(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        fakes = EngineFakes(self, [imei_records(OTHER1, OTHER2), imei_records()])
        ctx = FakeCtx()
        result = self.service.restore(ctx, plan, False)
        self.assertEqual(len(fakes.writes), 1)
        serial, imeis, directory, initialize_blank = fakes.writes[0]
        self.assertEqual((serial, imeis, initialize_blank), (SERIAL, [IMEI1, IMEI2], False))
        self.assertEqual(directory.parent.parent, self.root / 'restore-sessions')
        self.assertEqual(ctx.record_dir, directory.parent)
        self.assertEqual(ctx.steps, ['Enter service mode', 'Write & read back', 'Restart & verify', 'Back to normal'])
        self.assertEqual(fakes.mocks['enter_meta'].call_count, 2)
        self.assertEqual(len(fakes.left), 2)
        self.assertTrue(result['verified'])
        self.assertTrue((directory.parent / 'verified.json').is_file())
        review = json.loads((directory.parent / 'review.json').read_text())
        self.assertEqual(review['record_id'], record)

    def test_restore_fails_when_restart_lost_the_values(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        EngineFakes(self, [imei_records(OTHER1, OTHER2), imei_records(OTHER1, OTHER2)])
        with self.assertRaisesRegex(ValueError, 'did not persist'):
            self.service.restore(FakeCtx(), plan, False)

    def test_restore_initialises_blank_records(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        blank = imei_records()
        blank[2] = BLANK
        fakes = EngineFakes(self, [blank, imei_records()])
        ctx = FakeCtx()
        result = self.service.restore(ctx, plan, False)
        self.assertTrue(fakes.writes[0][3])
        self.assertEqual(result['initialized_blank'], [2])
        self.assertIn({'msg': 'Initialising empty IMEI record for SIM 2', 'level': 'warn'}, ctx.logs)
        review = json.loads((ctx.record_dir / 'review.json').read_text())
        self.assertEqual(review['initialize_blank'], [2])

    def test_restore_skips_write_when_values_already_match(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        fakes = EngineFakes(self, [imei_records()])
        result = self.service.restore(FakeCtx(), plan, False)
        self.assertEqual(fakes.writes, [])
        self.assertEqual(fakes.left, ['/dev/ttyACM0'])
        self.assertFalse(result['written'])

    def test_nothing_to_restore_touches_no_phone(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot(OTHER_SERIAL, OTHER1, OTHER2))
        plan = self.service.restore_plan(record, ut_device(), False)
        fakes = EngineFakes(self, [])
        with self.assertRaisesRegex(NothingWritten, 'Nothing to restore'):
            self.service.restore(FakeCtx(), plan, False)
        fakes.mocks['enter_meta'].assert_not_called()

    def test_cancel_before_write_returns_normally_after_leaving_meta(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        fakes = EngineFakes(self, [imei_records(OTHER1, OTHER2)])
        ctx = FakeCtx()
        fakes.mocks['inspect_imeis'].side_effect = lambda s, serial: (
            setattr(ctx, 'cancelled', True) or ({}, imei_records(OTHER1, OTHER2), values_of(imei_records(OTHER1, OTHER2))))
        result = self.service.restore(ctx, plan, False)
        self.assertTrue(result['cancelled'])
        self.assertEqual(fakes.writes, [])
        self.assertEqual(fakes.left, ['/dev/ttyACM0'])

    def test_restore_refuses_other_target_than_reviewed(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        fakes = EngineFakes(self, [])
        with self.assertRaisesRegex(NothingWritten, 'different phone'):
            self.service.restore(FakeCtx(), plan, False, expected_serial=OTHER_SERIAL)
        fakes.mocks['enter_meta'].assert_not_called()

    def test_meta_entry_timeout_is_nothing_written(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        fakes = EngineFakes(self, [])
        fakes.mocks['enter_meta'].side_effect = TimeoutError('selected phone did not expose a verified META endpoint')
        with self.assertRaisesRegex(NothingWritten, 'META endpoint. Nothing was written'):
            self.service.restore(FakeCtx(), plan, False)
        self.assertEqual(fakes.writes, [])

    def test_restore_result_lists_no_blank_initialisation(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot())
        plan = self.service.restore_plan(record, ut_device(), False)
        EngineFakes(self, [imei_records(OTHER1, OTHER2), imei_records()])
        self.assertEqual(self.service.restore(FakeCtx(), plan, False)['initialized_blank'], [])


class JobKindTests(RecordsTestBase):
    def monitor(self, device):
        from brax_snwriter.app.devices import DeviceSnapshot
        monitor = mock.Mock()
        monitor.selected.return_value = DeviceSnapshot(**{k: v for k, v in device.items()})
        return monitor

    def test_kinds_and_mutating_flags(self):
        kinds = records_module.job_kinds(self.service, self.monitor(ut_device()))
        self.assertEqual({k: m for k, (_, m) in kinds.items()}, {'records.backup': False, 'records.restore': True})

    def test_backup_job_pauses_monitor(self):
        EngineFakes(self, [imei_records()])
        monitor = self.monitor(ut_device())
        fn, _ = records_module.job_kinds(self.service, monitor)['records.backup']
        fn(FakeCtx(), {})
        monitor.pause.assert_called_once()
        monitor.resume.assert_called_once()

    def test_restore_job_recomputes_plan_and_needs_ack(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot(OTHER_SERIAL, OTHER1, OTHER2))
        fakes = EngineFakes(self, [])
        monitor = self.monitor(ut_device())
        fn, _ = records_module.job_kinds(self.service, monitor)['records.restore']
        with self.assertRaisesRegex(NothingWritten, 'acknowledg'):
            fn(FakeCtx(), {'record_id': record, 'include_identity': True, 'confirm': 'RESTORE'})
        fakes.mocks['enter_meta'].assert_not_called()
        monitor.resume.assert_called_once()

    def test_restore_job_needs_typed_confirmation(self):
        record = self.save('20261101T100000Z-aaaaaaaaaaaa', snapshot(SERIAL, IMEI1, IMEI2))
        fakes = EngineFakes(self, [])
        monitor = self.monitor(ut_device())
        fn, _ = records_module.job_kinds(self.service, monitor)['records.restore']
        for confirm in (None, 'restore', 'WRITE'):
            with self.assertRaisesRegex(NothingWritten, 'not confirmed by typing RESTORE. Nothing was written'):
                fn(FakeCtx(), {'record_id': record, 'confirm': confirm})
        fakes.mocks['enter_meta'].assert_not_called()
        monitor.pause.assert_not_called()

    def test_restore_job_plan_error_is_nothing_written(self):
        fn, _ = records_module.job_kinds(self.service, self.monitor(ut_device()))['records.restore']
        with self.assertRaisesRegex(NothingWritten, 'No identity backup nope. Nothing was written'):
            fn(FakeCtx(), {'record_id': 'nope', 'confirm': 'RESTORE'})


class MetaHelperTests(unittest.TestCase):
    def test_ubuntu_touch_identity_refused_up_front_on_windows(self):
        with mock.patch.object(meta.platform_support, 'IS_WINDOWS', True):
            support = records_module.identity_support(ut_device())
            self.assertFalse(support['supported'])
            self.assertIn('not yet supported on Windows', support['reason'])
            with mock.patch.object(meta, 'boot_meta_from_preloader') as boot:
                with self.assertRaisesRegex(ValueError, 'not yet supported on Windows'):
                    meta.enter_meta(FakeCtx(), ut_device(), profiles.UBUNTU_TOUCH, None)
            boot.assert_not_called()
        with mock.patch.object(meta.platform_support, 'IS_WINDOWS', False):
            self.assertTrue(records_module.identity_support(ut_device())['supported'])

    def test_enter_meta_without_adb_waits_for_restart(self):
        ctx = FakeCtx()
        with mock.patch.object(meta, 'boot_meta_from_preloader',
                               return_value={'port': '/dev/ttyACM0', 'usb_location': '1-2:1.0'}) as boot, \
                mock.patch.object(meta, 'check_connection') as check:
            result = meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, None)
        self.assertEqual(result, {'port': '/dev/ttyACM0', 'usb_location': '1-2'})
        self.assertEqual(boot.call_args.args, (SERIAL, '1-2'))
        self.assertIs(boot.call_args.kwargs['profile'], profiles.UBUNTU_TOUCH)
        check.assert_not_called()
        self.assertTrue(any('Restart the phone now' in e['msg'] for e in ctx.logs))
        self.assertEqual(ctx.restart_flags, [True, False])  # waiting for the manual restart, then not
        # The prompt counts down to the end of the preloader watch.
        self.assertEqual(boot.call_args.kwargs['timeout'], meta.META_WINDOW)
        self.assertAlmostEqual(ctx.deadlines[0], time.time() + meta.META_WINDOW, delta=5)
        self.assertIsNone(ctx.deadlines[1])

    def test_cancel_while_waiting_for_the_restart_ends_the_job_as_cancelled(self):
        from brax_snwriter.app.jobs import JobCancelled
        from brax_snwriter.device_connection import WaitCancelled
        ctx = FakeCtx()

        def waiting(serial, location, *, cancelled, **kwargs):
            self.assertFalse(cancelled())
            ctx.cancelled = True
            self.assertTrue(cancelled())      # the wait is told about the Cancel button
            raise WaitCancelled()

        with mock.patch.object(meta, 'boot_meta_from_preloader', side_effect=waiting):
            with self.assertRaises(JobCancelled):
                meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, None)
        self.assertEqual(ctx.restart_flags, [True, False])

    def test_cancel_before_the_first_write_leaves_no_recovery_lock(self):
        from brax_snwriter.app.jobs import JobCancelled
        with self.assertRaises(JobCancelled) as caught:
            with meta.nothing_written_on_error():
                raise JobCancelled()
        self.assertTrue(caught.exception.nothing_written)

    def test_enter_meta_without_adb_clears_restart_wait_on_timeout(self):
        ctx = FakeCtx()
        with mock.patch.object(meta, 'boot_meta_from_preloader', side_effect=TimeoutError('no META')):
            with self.assertRaises(TimeoutError):
                meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, None)
        self.assertEqual(ctx.restart_flags, [True, False])

    def test_enter_meta_with_adb_does_not_wait_for_a_restart(self):
        ctx = FakeCtx()
        device = ut_device(fingerprint=profiles.BASEOS.fingerprint, profile='baseos')
        with mock.patch.object(meta, 'check_connection', return_value={'usb_location': '3-1'}), \
                mock.patch.object(meta, 'boot_meta', return_value={'port': 'COM5', 'usb_location': '3-1'}):
            meta.enter_meta(ctx, device, profiles.BASEOS, '/usr/bin/adb')
        self.assertEqual(ctx.restart_flags, [])

    def test_enter_meta_with_adb_checks_connection_first(self):
        device = ut_device(fingerprint=profiles.BASEOS.fingerprint, profile='baseos')
        with mock.patch.object(meta, 'check_connection', return_value={'usb_location': '3-1'}) as check, \
                mock.patch.object(meta, 'boot_meta',
                                  return_value={'port': 'COM5', 'usb_location': '3-1:x.1'}) as boot:
            result = meta.enter_meta(FakeCtx(), device, profiles.BASEOS, '/usr/bin/adb', operation='serial')
        check.assert_called_once_with('/usr/bin/adb', SERIAL, 'serial')
        self.assertEqual(boot.call_args.args, ('/usr/bin/adb', SERIAL, '3-1'))
        self.assertEqual(result, {'port': 'COM5', 'usb_location': '3-1'})

    def test_enter_meta_with_adb_needs_adb(self):
        with self.assertRaisesRegex(ValueError, 'ADB'):
            meta.enter_meta(FakeCtx(), ut_device(), profiles.BASEOS, None)

    def test_leave_meta_without_adb_cannot_confirm(self):
        ctx = FakeCtx()
        with mock.patch.object(meta, 'return_normal', return_value={'state': 'meta_exited'}) as normal:
            result = meta.leave_meta(ctx, '/dev/ttyACM0', ut_device(), profiles.UBUNTU_TOUCH, None)
        self.assertFalse(result['normal_confirmed'])
        self.assertIs(normal.call_args.kwargs['profile'], profiles.UBUNTU_TOUCH)
        self.assertTrue(any(e['level'] == 'warn' for e in ctx.logs))

    def test_leave_meta_with_adb_is_confirmed(self):
        with mock.patch.object(meta, 'return_normal', return_value={'state': 'normal_boot_verified'}) as normal:
            result = meta.leave_meta(FakeCtx(), 'COM5', ut_device(), profiles.BASEOS, 'adb', expected_after='X')
        self.assertTrue(result['normal_confirmed'])
        self.assertEqual(normal.call_args.kwargs['expected_after'], 'X')

    def test_monitor_paused_resumes_on_error(self):
        monitor = mock.Mock()
        with self.assertRaises(RuntimeError):
            with meta.monitor_paused(monitor):
                monitor.pause.assert_called_once()
                raise RuntimeError('boom')
        monitor.resume.assert_called_once()


if __name__ == '__main__':
    unittest.main()
